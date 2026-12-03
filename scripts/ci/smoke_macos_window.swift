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

func smoke(_ path: String) throws {
    guard CGSessionCopyCurrentDictionary() != nil else {
        print("::notice::No macOS WindowServer login session; Launch Services window check skipped.")
        return
    }
    let executable = URL(fileURLWithPath: path).resolvingSymlinksInPath()
    let bundle = executable.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
    guard bundle.pathExtension == "app" else { throw failure("Expected the installed application bundle") }
    let ports: [UInt16] = [3000, 8081, 16969, 16970, 15061, 18083, 18333]
    guard ports.allSatisfy(portAvailable) else { throw failure("Workspace ports are already in use") }

    let files = FileManager.default
    let temp = files.temporaryDirectory.appendingPathComponent("strandcase-gui-" + UUID().uuidString)
    try files.createDirectory(at: temp, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
    let configuration = NSWorkspace.OpenConfiguration()
    configuration.createsNewApplicationInstance = true
    configuration.environment = ["XDG_DATA_HOME": temp.path]
    var launched: NSRunningApplication?
    var launchError: Error?
    NSWorkspace.shared.openApplication(at: bundle, configuration: configuration) { app, error in
        launched = app
        launchError = error
    }
    guard waitUntil(40, { launched != nil || launchError != nil }),
          let app = launched,
          app.executableURL?.resolvingSymlinksInPath().path == executable.path else {
        throw failure("Launch Services could not open the requested Strandcase executable")
    }

    func quit() {
        if !app.isTerminated { _ = app.terminate() }
        if !waitUntil(60, { app.isTerminated }) {
            kill(app.processIdentifier, SIGTERM)
            _ = waitUntil(20, { app.isTerminated })
        }
    }
    defer {
        quit()
        if app.isTerminated && ports.allSatisfy(portAvailable) {
            try? files.removeItem(at: temp)
        }
    }

    let token = temp.appendingPathComponent("strandcase/workspace/secrets/site-token")
    guard try waitUntil(240, {
        guard !app.isTerminated else { throw failure("App quit before opening the managed workspace") }
        let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements],
                                                 kCGNullWindowID) as? [[String: Any]] ?? []
        guard windows.contains(where: {
            ($0[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == app.processIdentifier &&
            ($0[kCGWindowLayer as String] as? NSNumber)?.intValue == 0
        }), files.fileExists(atPath: token.path) else { return false }
        return try ownerSiteIsReady()
    }) else { throw failure("The managed app did not open its window and reach the local owner site") }

    // NSRunningApplication.terminate sends the normal application quit request.
    guard app.terminate(), waitUntil(90, { app.isTerminated }),
          waitUntil(15, { ports.allSatisfy(portAvailable) }) else {
        throw failure("Quitting the app did not close its managed workspace")
    }
    print("Launch Services opened Strandcase with its owner site. Quitting released its workspace listeners.")
}

try smoke(CommandLine.arguments[1])
