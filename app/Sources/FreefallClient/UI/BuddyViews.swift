import AppKit
import SwiftUI

/// Inner glyph: pause bars, check or "!".
struct BuddyGlyph: View {
    let state: BuddyState
    var body: some View {
        Group {
            switch state {
            case .paused, .waiting:
                HStack(spacing: 2.2) {
                    RoundedRectangle(cornerRadius: 0.8).frame(width: 2.2, height: 7)
                    RoundedRectangle(cornerRadius: 0.8).frame(width: 2.2, height: 7)
                }
            case .error:
                Text("!").font(.system(size: 10, weight: .heavy))
            case .done:
                Image(systemName: "checkmark").font(.system(size: 7.5, weight: .heavy))
            default:
                EmptyView()
            }
        }
        .foregroundStyle(.white)
        .frame(width: 14, height: 14)
        .background(Circle().fill(Theme.Gradient.body(for: state)).opacity(state.hasBadge ? 1 : 0))
        .overlay(Circle().stroke(.white, lineWidth: 1.2).opacity(state.hasBadge ? 1 : 0))
        .position(x: 20, y: 20)
        .transition(.scale.combined(with: .opacity))
    }
}

/// The companion: a black cursor in a blue glow, so it is never mistaken for
/// the user's pointer. A badge marks the states that need a look. 28 x 28,
/// tip at (3, 3).
public struct BuddyView: View {
    public let state: BuddyState
    public var breath: Double = 0
    public var burst: Double? = nil  // seconds since a done burst started

    public init(state: BuddyState, breath: Double = 0, burst: Double? = nil) {
        self.state = state
        self.breath = breath
        self.burst = burst
    }

    var glow: (Color, CGFloat, CGFloat) {
        switch state {
        case .waiting, .paused: return (Theme.Palette.hold.opacity(0.45), 7, 4)
        case .error: return (Theme.Palette.cutaway.opacity(0.4), 6, 4)
        case .working: return (Theme.Palette.canopy.opacity(0.85), 9, 1)
        default: return (Theme.Palette.canopy.opacity(0.65), 7, 1)
        }
    }

    public var body: some View {
        ZStack {
            if let b = burst, b < 0.6 {
                Circle().stroke(Theme.Palette.landed, lineWidth: 2)
                    .frame(width: 22, height: 22)
                    .scaleEffect(0.6 + 1.6 * (b / 0.6))
                    .opacity(0.5 * (1 - b / 0.6))
                    .position(x: 10, y: 13)
            }
            // The white edge sits outside the black, so the arrow keeps its weight.
            if Theme.Accessibility.increaseContrast {
                CursorShape().stroke(.black, style: StrokeStyle(lineWidth: 5, lineJoin: .round))
            }
            CursorShape().stroke(.white, style: StrokeStyle(lineWidth: 3, lineJoin: .round))
            CursorShape().fill(.black)
            BuddyGlyph(state: state)
        }
        .frame(width: 28, height: 28)
        .compositingGroup()
        .shadow(color: glow.0, radius: glow.1, y: glow.2)
        .scaleEffect(1 + 0.035 * breath, anchor: Theme.Buddy.pivot)
        .offset(y: -1.5 * breath)
        .animation(.easeInOut(duration: Theme.Duration.fast), value: state)
        .accessibilityHidden(true)
    }
}

extension BuddyState {
    /// States with a mark on the cursor.
    var hasBadge: Bool { self == .paused || self == .waiting || self == .error || self == .done }
}

/// Freefall at the top of the screen, always up: the cloud, and a pill with
/// its status hanging from it.
public struct StatusIndicator<Pill: View>: View {
    static var cloud: CGFloat { 54 }
    /// How far the cloud overlaps the pill.
    static var overlap: CGFloat { 7 }

    let state: BuddyState
    let micLevel: Double
    let time: Double
    let pill: Pill

    public init(state: BuddyState, micLevel: Double = 0, time: Double = 0, @ViewBuilder pill: () -> Pill) {
        self.state = state
        self.micLevel = micLevel
        self.time = time
        self.pill = pill()
    }

    public var body: some View {
        let still = Theme.Motion.reduce
        let turning = !still && (state == .thinking || state == .working)
        VStack(spacing: -Self.overlap) {
            CloudMark(.soft(state), size: Self.cloud, spin: .degrees(turning ? (time * 40).truncatingRemainder(dividingBy: 360) : 0))
                .shadow(color: .black.opacity(0.14), radius: 5, y: 2)
                // The cloud swells with the user's voice.
                .scaleEffect((state == .listening || state == .idle) && !still ? 1 + 0.16 * micLevel : 1, anchor: .bottom)
                .zIndex(1)
                .allowsHitTesting(false)
            pill
        }
        .fixedSize()
    }
}

/// The capsule under the cloud: what Freefall is doing, and Stop while it does.
public struct LabelPill: View {
    public let state: BuddyState
    public let text: String
    public var time: Double = 0
    let stop: Bool
    public var onStop: () -> Void

    public init(state: BuddyState, text: String, time: Double = 0, stop: Bool? = nil, onStop: @escaping () -> Void) {
        self.stop = stop ?? (state != .idle)
        self.state = state
        self.text = text
        self.time = time
        self.onStop = onStop
    }

    public var body: some View {
        HStack(spacing: 8) {
            labelText
            if stop {
                Button(action: onStop) {
                    ZStack {
                        Circle().fill(Theme.Palette.ink)
                        RoundedRectangle(cornerRadius: 2).fill(Theme.Palette.surface).frame(width: 7.5, height: 7.5)
                    }
                    .frame(width: 18, height: 18)
                    .contentShape(Circle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel(state == .idle ? "Stop listening" : "Stop task")
            }
        }
        .padding(.leading, 13)
        .padding(.trailing, stop ? 6 : 13)
        .frame(height: 30)
        .background {
            // Solid, so the word reads over any window; the shadow falls from
            // the capsule alone, not from the text on it.
            Capsule().fill(Theme.Palette.surface)
                .overlay(Capsule().stroke(Theme.Accessibility.increaseContrast ? Theme.Palette.ink.opacity(0.5) : Theme.Palette.hairline, lineWidth: 0.5))
                .shadow(color: .black.opacity(0.18), radius: 8, y: 4)
        }
        .fixedSize()
        .accessibilityElement(children: .combine)
        .accessibilityLabel("Freefall, \(text)")
    }

    @ViewBuilder var labelText: some View {
        let t = Text(text).font(Theme.Typography.label).foregroundStyle(Theme.Palette.ink)
        if state == .thinking && !Theme.Motion.reduce {
            let phase = time.truncatingRemainder(dividingBy: 1.1) / 1.1
            t.overlay(
                LinearGradient(stops: [.init(color: .clear, location: max(0, phase - 0.25)),
                                       .init(color: Theme.Palette.sky, location: phase),
                                       .init(color: .clear, location: min(1, phase + 0.25))],
                               startPoint: .leading, endPoint: .trailing)
                    .mask(t)
            )
        } else {
            t.contentTransition(.interpolate)
        }
    }
}

/// Countdown ring + summary + Cancel / Now. Replaces the label pill.
public struct ConfirmPill: View {
    public let summary: String
    public let remaining: Double
    public let total: Double
    public var hovering = false
    public var onApprove: (BuddyModel.ConfirmSource) -> Void
    public var onCancel: () -> Void

    public init(summary: String, remaining: Double, total: Double, hovering: Bool = false,
                onApprove: @escaping (BuddyModel.ConfirmSource) -> Void, onCancel: @escaping () -> Void)
    {
        self.summary = summary
        self.remaining = remaining
        self.total = total
        self.hovering = hovering
        self.onApprove = onApprove
        self.onCancel = onCancel
    }

    public var body: some View {
        let secs = Int(remaining.rounded(.up))
        HStack(spacing: 8) {
            ZStack {
                Circle().stroke(hovering ? Theme.Palette.hold.opacity(0.2) : Theme.Palette.ink.opacity(0.12), lineWidth: 2.2)
                Circle().trim(from: 0, to: total > 0 ? remaining / total : 0)
                    .stroke(Theme.Palette.hold, style: StrokeStyle(lineWidth: 2.2, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                Text("\(secs)").font(Theme.Typography.monoStrong).foregroundStyle(Theme.Palette.ink)
            }
            .frame(width: 22, height: 22)
            Text(summary).font(Theme.Typography.label).foregroundStyle(Theme.Palette.ink).lineLimit(1)
            Text("in \(secs) s").font(Theme.Typography.callout.monospacedDigit()).foregroundStyle(Theme.Palette.ink2)
            Rectangle().fill(Theme.Palette.hairlineStrong).frame(width: 0.5, height: 18)
            Button("Cancel", action: onCancel)
                .buttonStyle(PillTextButton(color: Theme.Palette.ink, filled: true))
                .keyboardShortcut(.cancelAction)
            // No Return shortcut: a Return still on its way from the agent's
            // own typed line must never approve. Esc still cancels.
            Button("Now") { onApprove(Self.buttonSource()) }
                .buttonStyle(PillTextButton(color: Theme.Palette.canopy, filled: false))
        }
        .padding(.leading, 6)
        .padding(.trailing, 6)
        .frame(height: 34)
        .floatingSurface(Capsule(), material: .ultraThinMaterial)
        .fixedSize()
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Freefall wants to \(summary.lowercased()) in \(secs) seconds")
        .accessibilityAction(named: "Cancel", onCancel)
        .accessibilityAction(named: "Do it now") { onApprove(.accessibility) }
    }

    /// A click, or a key on the focused button (full keyboard access).
    static func buttonSource() -> BuddyModel.ConfirmSource {
        switch (NSApp as NSApplication?)?.currentEvent?.type {
        case .keyDown?, .keyUp?: return .key
        default: return .click
        }
    }
}

struct PillTextButton: ButtonStyle {
    let color: Color
    let filled: Bool
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(Theme.Typography.label)
            .foregroundStyle(color)
            .padding(.horizontal, 9)
            .frame(height: 22)
            .background(Capsule().fill(filled ? Theme.Palette.ink.opacity(configuration.isPressed ? 0.14 : 0.07) : .clear))
            .contentShape(Capsule())
    }
}

/// Rounded bubble with a tail toward the buddy.
public struct BubbleShape: Shape {
    public var tailOnLeft: Bool
    public func path(in r: CGRect) -> Path {
        let tail: CGFloat = 8
        let rect = CGRect(x: tailOnLeft ? r.minX + tail : r.minX, y: r.minY, width: r.width - tail, height: r.height)
        var p = Path(roundedRect: rect, cornerRadius: min(Theme.Radius.bubble, rect.height / 2), style: .continuous)
        let cy = r.midY
        if tailOnLeft {
            p.move(to: CGPoint(x: rect.minX + 1, y: cy - 5))
            p.addQuadCurve(to: CGPoint(x: r.minX, y: cy), control: CGPoint(x: rect.minX - 2, y: cy - 1))
            p.addQuadCurve(to: CGPoint(x: rect.minX + 1, y: cy + 5), control: CGPoint(x: rect.minX - 2, y: cy + 1))
        } else {
            p.move(to: CGPoint(x: rect.maxX - 1, y: cy - 5))
            p.addQuadCurve(to: CGPoint(x: r.maxX, y: cy), control: CGPoint(x: rect.maxX + 2, y: cy - 1))
            p.addQuadCurve(to: CGPoint(x: rect.maxX - 1, y: cy + 5), control: CGPoint(x: rect.maxX + 2, y: cy + 1))
        }
        return p
    }
}

public struct SpeechBubble: View {
    public let bubble: BuddyModel.Bubble
    public let time: Double
    public let tailOnLeft: Bool

    public var body: some View {
        let shown = String(bubble.text.prefix(bubble.visible(at: time)))
        HStack(spacing: 1) {
            Text(shown)
                .font(Theme.Typography.bubble)
                .foregroundStyle(bubble.style == .transcript ? Theme.Palette.ink2 : Theme.Palette.ink)
            if bubble.style == .transcript {
                Rectangle().fill(Theme.Palette.canopy).frame(width: 1.5, height: 15)
                    .opacity(time.truncatingRemainder(dividingBy: 1) < 0.5 ? 1 : 0)
            }
        }
        .lineLimit(4)
        .frame(maxWidth: 240 - 24, alignment: .leading)
        .fixedSize(horizontal: false, vertical: true)
        .padding(.vertical, 9)
        .padding(.leading, 12 + (tailOnLeft ? 8 : 0))
        .padding(.trailing, 12 + (tailOnLeft ? 0 : 8))
        .floatingSurface(BubbleShape(tailOnLeft: tailOnLeft), material: .regularMaterial)
        .opacity(bubble.opacity(at: time))
        .offset(y: -4 * (1 - bubble.opacity(at: time)))
        .accessibilityHidden(true)
    }
}
