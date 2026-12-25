import AppKit
import FreefallCore

/// Reads the target app's element table (`ax.elements`) with the same walk
/// `ax.query` uses (`AXSearch`), and re-reads one element before acting.
///
/// Privacy: only the app the capture is bound to (pid plus start time) is
/// read, never another app; password fields are listed by role and frame
/// only and nothing under them is read; elements whose top-left is not on the frame are skipped.
public enum ElementReader {
    /// Roles the model acts on directly (listed first).
    static let actionable: Set<String> = AXNode.textRoles.union(AXNode.pressRoles).union(["AXCell", "AXRow", "AXSecureTextField"])

    public static func snapshot(_ n: AXNode) -> ElementSnapshot? {
        let role = n.role
        guard !role.isEmpty, let f = n.frame else { return nil }  // gone, or not on screen
        return snapshot(role: role, title: n.title, label: n.label, placeholder: n.string("AXPlaceholderValue") ?? "", id: n.identifier,
                        frame: f, enabled: n.enabled, pid: n.pid)
    }

    static func snapshot(role: String, title: String, label: String, placeholder: String, id: String, frame f: CGRect,
                         enabled: Bool?, pid: pid_t) -> ElementSnapshot {
        ElementSnapshot(role: role, name: [title, label, placeholder, id].joined(separator: "\u{1F}"),
                        frame: [Double(f.minX), Double(f.minY), Double(f.width), Double(f.height)], enabled: enabled ?? true, pid: pid)
    }

    /// The numbered table for one frame: actionable and enabled first, at most `limit`.
    public static func table(of app: NSRunningApplication?, mapping: Mapping?, limit: Int = ElementOrdering.defaultLimit)
        -> (entries: [ElementEntry<AXNode>], truncated: Bool)
    {
        let (_, found) = AXSearch.collect(of: app, mapping: mapping, limit: limit * 3, maxNodes: 4000)
        let entries: [ElementEntry<AXNode>] = found.compactMap { node, info, read in
            guard let snap = read ?? snapshot(node) else { return nil }
            return ElementEntry(info: info, actionable: actionable.contains(info.role), snapshot: snap, ref: node)
        }
        let (numbered, cut) = ElementOrdering.numbered(entries, limit: limit)
        return (numbered, cut || found.count >= limit * 3)
    }
}
