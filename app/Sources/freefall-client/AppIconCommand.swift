import AppKit
import FreefallClient
import SwiftUI

/// `freefall-client app-icon [--out Resources/AppIcon.icns] [--preview PNG]`:
/// draws the Dock icon from the same shapes the app uses. Run it after
/// changing `CloudMark`, and commit the result.
@MainActor
enum AppIconCommand {
    static func run(_ args: Args) {
        let out = args.options["out"] ?? "Resources/AppIcon.icns"
        let fm = FileManager.default
        let set = fm.temporaryDirectory.appendingPathComponent("Freefall-\(ProcessInfo.processInfo.processIdentifier).iconset")
        do {
            try fm.createDirectory(at: set, withIntermediateDirectories: true)
            defer { try? fm.removeItem(at: set) }
            for points in [16, 32, 128, 256, 512] {
                for scale in [1, 2] {
                    let name = "icon_\(points)x\(points)\(scale == 2 ? "@" + "2x" : "").png"
                    try png(points * scale).write(to: set.appendingPathComponent(name))
                }
            }
            if let preview = args.options["preview"] { try png(1024).write(to: URL(fileURLWithPath: preview)) }
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
            p.arguments = ["-c", "icns", set.path, "-o", out]
            try p.run()
            p.waitUntilExit()
            guard p.terminationStatus == 0 else { fail("iconutil failed with status \(p.terminationStatus)") }
            print("wrote \(out)")
        } catch { fail("app-icon: \(error.localizedDescription)") }
    }

    static func png(_ pixels: Int) throws -> Data {
        let r = ImageRenderer(content: AppIconView(size: CGFloat(pixels)))
        r.scale = 1
        guard let image = r.cgImage, let data = NSBitmapImageRep(cgImage: image).representation(using: .png, properties: [:]) else {
            throw CocoaError(.fileWriteUnknown)
        }
        return data
    }
}
