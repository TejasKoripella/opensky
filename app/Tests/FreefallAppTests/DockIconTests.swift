import Foundation
import Testing

/// Freefall shows in the Dock: no `LSUIElement`, and an icon to show.
@Test func theAppHasADockIcon() throws {
    let resources = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent("../../Resources")
    let data = try Data(contentsOf: resources.appendingPathComponent("Freefall-Info.plist"))
    let info = try #require(PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
    #expect(info["LSUIElement"] == nil && info["LSBackgroundOnly"] == nil)
    let icon = try #require(info["CFBundleIconFile"] as? String)
    #expect(FileManager.default.fileExists(atPath: resources.appendingPathComponent("\(icon).icns").path))
}
