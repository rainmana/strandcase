// Launch the .app as Finder does. No Accessibility or Screen Recording grant is needed.
import AppKit
import CoreGraphics
import Darwin
import Foundation

func failure(_ message: String) -> NSError {
    NSError(domain: "StrandcaseSmoke", code: 1, userInfo: [NSLocalizedDescriptionKey: message])
}

func waitUntil(_ seconds: TimeInterval, _ test: () throws -> Bool) rethrows -> Bool {
    let deadline = ProcessInfo.processInfo.systemUptime + seconds
    repeat {
        if try test() { return true }
        RunLoop.current.run(until: Date().addingTimeInterval(0.25))
    } while ProcessInfo.processInfo.systemUptime < deadline
    return false
}

func portAvailable(_ port: UInt16) -> Bool {
    let fd = socket(AF_INET, SOCK_STREAM, 0)
    guard fd >= 0 else { return false }
    defer { close(fd) }
    var reuse: Int32 = 1
    guard setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &reuse, socklen_t(MemoryLayout<Int32>.size)) == 0 else {
        return false
    }
    var address = sockaddr_in()
    address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
    address.sin_family = sa_family_t(AF_INET)
    address.sin_port = port.bigEndian
    address.sin_addr.s_addr = inet_addr("127.0.0.1")
    return withUnsafePointer(to: &address) { pointer in
        pointer.withMemoryRebound(to: sockaddr.self, capacity: 1) {
            bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size)) == 0
        }
    }
}

func ownerSiteIsReady() throws -> Bool {
    let curl = Process()
    let output = Pipe()
    curl.executableURL = URL(fileURLWithPath: "/usr/bin/curl")
    curl.arguments = ["--disable", "--noproxy", "*", "--silent", "--fail", "--max-time", "2",
                      "--header", "Host: localhost:3000", "http://127.0.0.1:3000/papi/v1/whoami"]
    curl.standardOutput = output
    curl.standardError = FileHandle.nullDevice
    try curl.run()
    let data = output.fileHandleForReading.readDataToEndOfFile()
    curl.waitUntilExit()
    guard curl.terminationStatus == 0,
          let value = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let user = value["user"] as? [String: Any] else { return false }
    return user["displayName"] as? String == "Owner"
}

// NSWorkspace delivers its completion on a concurrent queue.
final class LaunchReply: @unchecked Sendable {
    private let lock = NSLock()
    private var value: (NSRunningApplication?, Error?)?

    func complete(_ app: NSRunningApplication?, _ error: Error?) {
        lock.lock()
        value = (app, error)
        lock.unlock()
    }

    func read() -> (NSRunningApplication?, Error?)? {
        lock.lock()
        defer { lock.unlock() }
        return value
    }
}

func sameFile(_ first: URL?, _ second: URL) -> Bool {
    guard let first = first else { return false }
    var a = stat()
    var b = stat()
    return stat(first.path, &a) == 0 && stat(second.path, &b) == 0 &&
           a.st_dev == b.st_dev && a.st_ino == b.st_ino
}

// libproc exposes the kernel's executable path independently of Launch Services.
// The function is public in <libproc.h>, which has no Swift module in older SDKs.
func kernelExecutable(_ pid: pid_t) -> URL? {
    guard let lib = dlopen("/usr/lib/libproc.dylib", RTLD_LAZY) else { return nil }
    defer { dlclose(lib) }
    guard let symbol = dlsym(lib, "proc_pidpath") else { return nil }
    typealias ProcPath = @convention(c) (pid_t, UnsafeMutableRawPointer?, UInt32) -> Int32
    let getPath = unsafeBitCast(symbol, to: ProcPath.self)
    var bytes = [UInt8](repeating: 0, count: 4 * Int(MAXPATHLEN))
    let written = bytes.withUnsafeMutableBytes { (buffer: UnsafeMutableRawBufferPointer) in
        getPath(pid, buffer.baseAddress, UInt32(buffer.count))
    }
    guard written > 0, let path = String(bytes: bytes.prefix(while: { $0 != 0 }), encoding: .utf8) else {
        return nil
    }
    return URL(fileURLWithPath: path)
}

func windowOwners() -> Set<pid_t> {
    let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements],
                                             kCGNullWindowID) as? [[String: Any]] ?? []
    return Set(windows.compactMap { window in
        guard (window[kCGWindowLayer as String] as? NSNumber)?.intValue == 0 else { return nil }
        return (window[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value
    })
}

func launchFailure(_ error: Error) -> NSError {
    var causes: [String] = []
    var item: NSError? = error as NSError
    while let cause = item, causes.count < 5 {
        causes.append("\(cause.domain) \(cause.code): \(cause.localizedDescription)")
        item = cause.userInfo[NSUnderlyingErrorKey] as? NSError
    }
    return failure("Launch Services refused the application. " + causes.joined(separator: " / "))
}

func smoke(_ path: String) throws {
    guard CGSessionCopyCurrentDictionary() != nil else {
        print("::notice::No macOS WindowServer login session; Launch Services window check skipped.")
        return
    }
    let executable = URL(fileURLWithPath: path).resolvingSymlinksInPath()
    let bundle = executable.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    guard bundle.pathExtension == "app", let installed = Bundle(url: bundle),
          let bundleID = installed.bundleIdentifier, sameFile(installed.executableURL, executable) else {
        throw failure("Installed .app metadata does not identify the requested executable")
    }
    let ports: [UInt16] = [3000, 8081, 16969, 16970, 15061, 18083, 18333]
    guard ports.allSatisfy(portAvailable) else { throw failure("Workspace ports are already in use") }

    let files = FileManager.default
    let temp = files.temporaryDirectory.appendingPathComponent("strandcase-gui-" + UUID().uuidString)
    try files.createDirectory(at: temp, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
    let token = temp.appendingPathComponent("strandcase/workspace/secrets/site-token")
    let workspace = NSWorkspace.shared
    let existing = Set(workspace.runningApplications.map { $0.processIdentifier })
    let reply = LaunchReply()
    let matches = { (app: NSRunningApplication) in
        sameFile(app.bundleURL, bundle) || sameFile(app.executableURL, executable)
    }
    var tested: NSRunningApplication?
    // Register teardown before asking Launch Services to create a process. A failed
    // callback can still leave a newly registered instance of the requested bundle.
    defer {
        let candidates = [tested, reply.read()?.0].compactMap { $0 } +
            NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).filter {
                matches($0) || sameFile(kernelExecutable($0.processIdentifier), executable)
            }
        var stopped = Set<pid_t>()
        for app in candidates where !existing.contains(app.processIdentifier) && !app.isTerminated &&
                                    stopped.insert(app.processIdentifier).inserted {
            _ = app.terminate()
            if !waitUntil(15, { app.isTerminated }) {
                _ = app.forceTerminate()
                _ = waitUntil(10, { app.isTerminated })
            }
        }
        if waitUntil(15, { ports.allSatisfy(portAvailable) }) { try? files.removeItem(at: temp) }
    }

    let configuration = NSWorkspace.OpenConfiguration()
    configuration.createsNewApplicationInstance = true
    configuration.activates = true
    configuration.environment = ["XDG_DATA_HOME": temp.path]
    print("Requesting a new instance of the installed .app through Launch Services")
    workspace.openApplication(at: bundle, configuration: configuration) { app, error in
        reply.complete(app, error)
    }
    guard waitUntil(40, { reply.read() != nil }), let (returned, error) = reply.read() else {
        throw failure("Launch Services did not complete the open request within 40 seconds")
    }
    if let error = error { throw launchFailure(error) }
    guard let app = returned, app.processIdentifier > 0 else {
        throw failure("Launch Services returned no running process for the installed .app")
    }
    let pid = app.processIdentifier
    guard !existing.contains(pid) else { throw failure("Launch Services reused a pre-existing process") }
    tested = app
    guard try waitUntil(20, {
        if app.isTerminated { throw failure("Launched process \(pid) exited before reporting its bundle identity") }
        let current = NSRunningApplication(processIdentifier: pid) ?? app
        return matches(current) && sameFile(kernelExecutable(pid), executable)
    }) else {
        let current = NSRunningApplication(processIdentifier: pid) ?? app
        let actual = kernelExecutable(pid)
        let mainWindow = windowOwners().contains { sameFile(kernelExecutable($0), executable) }
        let ready = (try? ownerSiteIsReady()) == true
        throw failure("Launch Services PID \(pid) did not identify the installed .app. " +
                      "Bundle ID \(current.bundleIdentifier ?? "<none>"), " +
                      "bundle URL \(current.bundleURL?.path ?? "<unavailable>"), " +
                      "executable URL \(current.executableURL?.path ?? "<unavailable>"), " +
                      "kernel executable \(actual?.path ?? "<unavailable>"), " +
                      "installed executable owns window: \(mainWindow), " +
                      "private workspace initialized: \(files.fileExists(atPath: token.path)), " +
                      "owner site ready: \(ready)")
    }
    print("Verified installed bundle identity for Launch Services PID \(pid)")
    var sawWindow = false
    var sawToken = false
    guard try waitUntil(240, {
        guard !app.isTerminated else { throw failure("App quit before opening the managed workspace") }
        sawWindow = windowOwners().contains(pid)
        sawToken = files.fileExists(atPath: token.path)
        guard sawWindow && sawToken else { return false }
        return try ownerSiteIsReady()
    }) else {
        throw failure("Timed out waiting for the managed owner site. App window visible: \(sawWindow); " +
                      "private workspace initialized: \(sawToken)")
    }

    guard app.terminate() else { throw failure("Launch Services refused the normal app quit request") }
    guard waitUntil(90, { app.isTerminated }) else { throw failure("The app did not quit within 90 seconds") }
    guard waitUntil(15, { ports.allSatisfy(portAvailable) }) else { throw failure("Workspace listeners survived app quit") }
    print("Launch Services opened Strandcase with its owner site. Quitting released its workspace listeners.")
}

do {
    guard CommandLine.arguments.count == 2 else { throw failure("Expected the installed Strandcase executable path") }
    try smoke(CommandLine.arguments[1])
} catch {
    FileHandle.standardError.write(Data(("macOS window smoke failed: " + (error as NSError).localizedDescription + "\n").utf8))
    exit(EXIT_FAILURE)
}
