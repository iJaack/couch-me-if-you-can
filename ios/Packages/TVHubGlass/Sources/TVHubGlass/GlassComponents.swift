import SwiftUI

public enum GlassDestination: String, Hashable, CaseIterable {
    case home = "Home", discover = "Discover", library = "Library", search = "Search"
}

/// A native tab bar can move between the Duo's status rail and bottom edge.
/// Give each tab a separate root so SwiftUI retains its scroll and search state.
public struct GlassDock<Content: View>: View {
    @Binding private var selection: GlassDestination
    private let content: (GlassDestination) -> Content

    public init(selection: Binding<GlassDestination>, @ViewBuilder content: @escaping (GlassDestination) -> Content) {
        _selection = selection
        self.content = content
    }

    public var body: some View {
        TabView(selection: $selection) {
            Tab("Home", systemImage: "house.fill", value: .home) { content(.home) }
            Tab("Discover", systemImage: "safari.fill", value: .discover) { content(.discover) }
            Tab("Library", systemImage: "bookmark.fill", value: .library) { content(.library) }
            #if os(macOS)
            Tab("Search", systemImage: "magnifyingglass", value: .search) { content(.search) }
            #else
            Tab(value: .search, role: .search) { content(.search) }
            #endif
        }
        #if os(iOS)
        .tabViewStyle(.tabBarOnly)
        #endif
    }
}

/// A circular secondary action that can also participate in a glass morph.
public struct GlassIconButton: View {
    private let title: String
    private let symbol: String
    private let size: CGFloat
    private let action: () -> Void
    @Environment(\.accessibilityReduceTransparency) private var opaque
    @Environment(\.colorSchemeContrast) private var contrast

    public init(_ title: String, symbol: String, size: CGFloat = 48, action: @escaping () -> Void) {
        self.title = title
        self.symbol = symbol
        self.size = max(44, size)
        self.action = action
    }

    public var body: some View {
        Button(action: action) {
            Image(systemName: symbol)
                .font(.system(size: size * 0.41, weight: .semibold))
                .contentTransition(.symbolEffect(.replace))
                .frame(width: size, height: size)
                .contentShape(.circle)
        }
        .buttonStyle(.plain)
        .glassEffect(opaque || contrast == .increased ? .regular.interactive() : .clear.interactive(), in: .circle)
        .accessibilityLabel(title)
    }
}

public struct GlassPlayButton: View {
    private let title: String
    private let symbol: String
    private let action: () -> Void

    public init(_ title: String, symbol: String = "play.fill", action: @escaping () -> Void) {
        self.title = title
        self.symbol = symbol
        self.action = action
    }

    public var body: some View {
        Button(action: action) {
            Label(title, systemImage: symbol)
                .font(.headline)
                .foregroundStyle(.black)
                .padding(.horizontal, 5)
                .frame(minHeight: 28)
        }
        .buttonStyle(.glassProminent)
        .controlSize(.large)
        .tint(.white)
    }
}

public struct GlassConnectionButton: View {
    public enum Status: String {
        case home = "Home", connected = "Away", disconnected = "Offline", privateNetwork = "Tailscale", hosting = "Hosting"

        fileprivate var spokenValue: String {
            switch self {
            case .home, .connected: rawValue + " via Tailscale"
            case .disconnected: "Offline"
            case .privateNetwork: "Connected through Tailscale"
            case .hosting: "Server on this Mac"
            }
        }
    }
    private let status: Status
    private let action: () -> Void

    public init(status: Status, action: @escaping () -> Void) {
        self.status = status
        self.action = action
    }

    public var body: some View {
        Button(action: action) {
            HStack(spacing: 7) {
                Image(systemName: status == .disconnected ? "exclamationmark.triangle.fill" : "circle.fill")
                    .font(.system(size: status == .disconnected ? 13 : 8))
                    .foregroundStyle(status == .disconnected ? Color.orange : Color.mint)
                Text(status.rawValue).font(.subheadline.weight(.semibold))
                Image(systemName: "chevron.down").font(.caption2.bold()).opacity(0.75)
            }
            .padding(.horizontal, 14)
            .frame(minHeight: 36)
            .contentShape(.capsule)
        }
        .buttonStyle(.plain)
        .glassEffect(.regular.interactive(), in: .capsule)
        .frame(minHeight: 44)
        .contentShape(.capsule)
        .accessibilityLabel("Connection")
        .accessibilityValue(status.spokenValue)
    }
}

/// The save action stays reachable. Secondary actions expand from one glass surface.
public struct GlassTitleActions: View {
    @Namespace private var namespace
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var expanded = false
    private let saved: Bool
    private let onSave: () -> Void
    private let onReplay: (() -> Void)?
    private let onDetails: (() -> Void)?

    public init(saved: Bool, onSave: @escaping () -> Void,
                onReplay: (() -> Void)? = nil, onDetails: (() -> Void)? = nil) {
        self.saved = saved
        self.onSave = onSave
        self.onReplay = onReplay
        self.onDetails = onDetails
    }

    public var body: some View {
        GlassEffectContainer(spacing: 9) {
            HStack(spacing: expanded ? 4 : 12) {
                GlassIconButton(saved ? "Remove from library" : "Save to library",
                                symbol: saved ? "checkmark" : "plus", size: 44, action: onSave)
                    .glassEffectID("save", in: namespace)
                if expanded || onDetails == nil, let onReplay {
                    GlassIconButton("Start over", symbol: "arrow.counterclockwise", size: 44, action: onReplay)
                        .glassEffectID("restart", in: namespace)
                }
                if expanded || onReplay == nil, let onDetails {
                    GlassIconButton("Title info", symbol: "info", size: 44) {
                        setExpanded(false)
                        onDetails()
                    }
                    .glassEffectID("info", in: namespace)
                }
                if onReplay != nil && onDetails != nil {
                    GlassIconButton(expanded ? "Close title actions" : "More title actions",
                                    symbol: expanded ? "xmark" : "ellipsis", size: 44) {
                        setExpanded(!expanded)
                    }
                    .glassEffectID("toggle", in: namespace)
                }
            }
        }
    }

    private func setExpanded(_ value: Bool) {
        withAnimation(reduceMotion ? nil : .snappy(duration: 0.38)) { expanded = value }
    }
}

/// A field for searches that stay in the current pane, with a persistent query binding.
public struct GlassSearchField: View {
    @Binding private var query: String
    private let prompt: String
    private let focus: FocusState<Bool>.Binding

    public init(_ prompt: String, query: Binding<String>, focus: FocusState<Bool>.Binding) {
        self.prompt = prompt
        _query = query
        self.focus = focus
    }

    public var body: some View {
        HStack(spacing: 9) {
            Image(systemName: "magnifyingglass").foregroundStyle(.secondary).accessibilityHidden(true)
            TextField(prompt, text: $query)
                .autocorrectionDisabled().focused(focus).submitLabel(.search)
            if !query.isEmpty {
                Button {
                    query = ""
                    focus.wrappedValue = true
                } label: {
                    Image(systemName: "xmark.circle.fill").frame(width: 44, height: 44)
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Clear search")
            }
        }
        .padding(.leading, 18)
        .padding(.trailing, 5)
        .frame(minHeight: 50)
        .glassEffect(.regular, in: .capsule)
    }
}
