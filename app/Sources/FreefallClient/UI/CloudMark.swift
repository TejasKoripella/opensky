import SwiftUI

/// Freefall's own cursor: a rounded arrow head in a 28 pt box, black with a
/// white edge. The painted tip is at (3, 3), which is the hotspot.
public struct CursorShape: Shape {
    public init() {}

    /// Design units: the tip lobe is centred on (0, 0), the right lobe on
    /// (62, 21) and the bottom lobe on (21, 67); `notch` is the inner corner.
    static let tipRadius: CGFloat = 20, lobeRadius: CGFloat = 19
    static let right = CGPoint(x: 62, y: 21), bottom = CGPoint(x: 21, y: 67), notch = CGPoint(x: 48, y: 46)
    /// Points per design unit in the 28 pt box.
    static let unit: CGFloat = 0.18

    public func path(in rect: CGRect) -> Path {
        let k = rect.width / 28 * Self.unit
        // The tip lobe's furthest point up and left lands on (3, 3).
        let tip = 3 * rect.width / 28 + Self.tipRadius * k * CGFloat(0.5).squareRoot()
        func p(_ q: CGPoint) -> CGPoint { CGPoint(x: rect.minX + tip + q.x * k, y: rect.minY + tip + q.y * k) }
        /// The direction square to `a` -> `b`, on its left as drawn (y down).
        func normal(_ a: CGPoint, _ b: CGPoint) -> Angle { .radians(atan2(b.y - a.y, b.x - a.x) - .pi / 2) }
        let top = normal(.zero, Self.right), left = normal(Self.bottom, .zero)
        let under = Angle.degrees(76), inner = Angle.degrees(14)  // where the lobes turn into the notch

        var path = Path()
        path.addArc(center: p(.zero), radius: Self.tipRadius * k, startAngle: left, endAngle: top, clockwise: false)
        path.addArc(center: p(Self.right), radius: Self.lobeRadius * k, startAngle: top, endAngle: under, clockwise: false)
        let b = p(Self.bottom), r = Self.lobeRadius * k
        path.addArc(tangent1End: p(Self.notch),
                    tangent2End: CGPoint(x: b.x + r * CGFloat(cos(inner.radians)), y: b.y + r * CGFloat(sin(inner.radians))),
                    radius: 7 * k)
        path.addArc(center: b, radius: r, startAngle: inner, endAngle: left, clockwise: false)
        path.closeSubpath()
        return path
    }
}

/// The cloud: six round lobes around a centre, turned a little so it never
/// sits square.
public struct CloudShape: Shape {
    public init() {}
    static let lobes = 6
    static let turn = Angle.degrees(-97)

    public func path(in rect: CGRect) -> Path {
        // Lobe centres and radii are both half the cloud's radius; two
        // neighbours cross at cos(30) of it, at 60 degrees round each lobe.
        let c = CGPoint(x: rect.midX, y: rect.midY), half = min(rect.width, rect.height) / 4
        var path = Path()
        for i in 0..<Self.lobes {
            let a = Self.turn + .degrees(Double(i) * 360 / Double(Self.lobes))
            path.addArc(center: CGPoint(x: c.x + half * CGFloat(cos(a.radians)), y: c.y + half * CGFloat(sin(a.radians))),
                        radius: half, startAngle: a - .degrees(60), endAngle: a + .degrees(60), clockwise: false)
        }
        path.closeSubpath()
        return path
    }
}

/// The cloud with the cursor inside: the app icon, the brand mark and the
/// indicator at the top of the screen.
public struct CloudMark: View {
    /// `vivid` is the icon; `soft` is the paler one on screen, in the state's colour.
    public enum Look: Equatable, Sendable { case vivid, soft(BuddyState) }

    struct Colors {
        var top: Color, bottom: Color, glow: Color, rim: Color, edge: Color
        static func hex(_ v: UInt32) -> Color { Color(nsColor: NSColor(hex: v)) }

        static func of(_ look: Look) -> Colors {
            switch look {
            case .vivid:
                return .init(top: hex(0x6FD6FA), bottom: hex(0x4C92F2), glow: hex(0x4A53EC), rim: hex(0xEAFEFF), edge: hex(0x6C97DC))
            case .soft(.waiting), .soft(.paused):
                return .init(top: hex(0xFFF1CF), bottom: hex(0xFFDB8E), glow: hex(0xF2A600), rim: hex(0xFFFBF0), edge: hex(0xE0A83C))
            case .soft(.error):
                return .init(top: hex(0xFFE1E6), bottom: hex(0xFFB4C1), glow: hex(0xE3365A), rim: hex(0xFFF6F7), edge: hex(0xDC7188))
            case .soft(.done):
                return .init(top: hex(0xDCF7EA), bottom: hex(0xA4E3C6), glow: hex(0x1FA971), rim: hex(0xF4FFFA), edge: hex(0x62B791))
            case .soft:
                return .init(top: hex(0xD6F0FD), bottom: hex(0xA3D0F8), glow: hex(0x4B95EE), rim: hex(0xF3FBFF), edge: hex(0x86B4E4))
            }
        }
    }

    let look: Look
    let size: CGFloat
    /// Turns the cloud; the cursor inside stays upright.
    let spin: Angle

    public init(_ look: Look = .vivid, size: CGFloat, spin: Angle = .zero) {
        self.look = look
        self.size = size
        self.spin = spin
    }

    public var body: some View {
        let c = Colors.of(look), vivid = look == .vivid
        let cloud = CloudShape()
        ZStack {
            cloud.fill(LinearGradient(colors: [c.top, c.bottom], startPoint: .top, endPoint: .bottom))
                .overlay(RadialGradient(colors: [c.glow.opacity(vivid ? 0.95 : 0.75), c.glow.opacity(0)],
                                        center: UnitPoint(x: 0.56, y: 0.74), startRadius: 0, endRadius: size * 0.30))
                .overlay {
                    // Light gathers at the edge, so each lobe reads as round.
                    cloud.rotation(spin).stroke(c.rim, lineWidth: size * (vivid ? 0.15 : 0.20)).blur(radius: size * 0.045)
                }
                .mask(cloud.rotation(spin))
            cloud.rotation(spin).stroke(c.edge.opacity(vivid ? 0.9 : 0.35), style: StrokeStyle(lineWidth: size * 0.008, lineJoin: .round))
            CursorShape()
                .fill(LinearGradient(colors: [Colors.hex(0x1F5A75), Colors.hex(0x07105E)], startPoint: .top, endPoint: UnitPoint(x: 0.5, y: 0.62)))
                .frame(width: size * 0.60, height: size * 0.60)
                // The arrow fills the top left of its box: this puts it in the middle.
                .offset(x: size * 0.065, y: size * 0.055)
        }
        .frame(width: size, height: size)
        .compositingGroup()  // a shadow falls from the whole mark, not from each layer in it
        .accessibilityHidden(true)
    }
}

/// The Dock icon: the vivid cloud on a pale tile, on Apple's 1024 grid.
public struct AppIconView: View {
    let size: CGFloat
    public init(size: CGFloat) { self.size = size }

    public var body: some View {
        let tile = size * 824 / 1024
        let shape = RoundedRectangle(cornerRadius: tile * 0.225, style: .continuous)
        ZStack {
            shape.fill(LinearGradient(colors: [CloudMark.Colors.hex(0xEDF3FE), CloudMark.Colors.hex(0xD5DDF2)], startPoint: .top, endPoint: .bottom))
                .overlay(shape.strokeBorder(.white.opacity(0.7), lineWidth: size * 0.005))
                .frame(width: tile, height: tile)
                .shadow(color: .black.opacity(0.28), radius: size * 0.014, y: size * 0.011)
            CloudMark(size: tile * 0.80)
                .shadow(color: CloudMark.Colors.hex(0x2B4C8C).opacity(0.38), radius: size * 0.012, y: size * 0.010)
        }
        .frame(width: size, height: size)
    }
}
