// Verify a standard window owned by the bundled executable. Owner PID and
// window layer are available without granting Screen Recording or Accessibility.
import AppKit
import CoreGraphics
import Foundation

func smoke(_ executable: String) throws {
    guard CGSessionCopyCurrentDictionary() != nil else {
        print("::notice::No macOS WindowServer login session; packaged GUI check skipped.")
        return
    }

    let app = Process()
    app.executableURL = URL(fileURLWithPath: executable)
    try app.run()
    defer { if app.isRunning { app.terminate() } }

    let deadline = Date().addingTimeInterval(60)
    while Date() < deadline {
        guard app.isRunning else {
            throw NSError(domain: "StrandcaseSmoke", code: 1,
                          userInfo: [NSLocalizedDescriptionKey: "App exited before opening a window"])
        }
        let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements],
                                                 kCGNullWindowID) as? [[String: Any]] ?? []
        if windows.contains(where: { window in
            (window[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == app.processIdentifier
                && (window[kCGWindowLayer as String] as? NSNumber)?.intValue == 0
        }) {
            print("The packaged macOS app opened an on-screen window.")
            return
        }
        Thread.sleep(forTimeInterval: 0.3)
    }
    throw NSError(domain: "StrandcaseSmoke", code: 2,
                  userInfo: [NSLocalizedDescriptionKey: "Timed out waiting for the app window"])
}

try smoke(CommandLine.arguments[1])
