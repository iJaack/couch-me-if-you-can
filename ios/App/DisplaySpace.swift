import SwiftUI

struct DisplaySpace: Equatable {
  var frame = CGRect.zero
  var leading: CGFloat = 0
  var trailing: CGFloat = 0
  var statusBottom: CGFloat = 0
  var sideRail: Bool { (leading > 0 || trailing > 0) && frame.height > frame.width }

  init() {}
  init(_ g: GeometryProxy) {
    #if os(iOS)
    if #available(iOS 27.1, *), g.reservedRegions(kind: .division).isEmpty {
      let insets = g.safeAreaInsets
      leading = insets.leading
      trailing = insets.trailing
      let safe = g.frame(in: .global)
      frame = CGRect(
        x: safe.minX - leading, y: safe.minY - insets.top,
        width: safe.width + leading + trailing,
        height: safe.height + insets.top + insets.bottom)
      // Measure the occupied corner in the same coordinate system as the host.
      let occupied =
        g.reservedRegions(kind: .occlusion)
        .filter { $0.frame.midY < safe.height / 2 }
        .map { safe.minY + $0.frame.maxY + $0.margins.bottom }
        .max() ?? 0
      statusBottom = max(occupied, safe.minY)
    }
    #endif
  }

  // Keep a conservative space for the four destinations while the dock is visible.
  func freeOfDock(_ row: CGRect) -> Bool {
    guard sideRail else { return false }
    let dockTop = frame.maxY - (4 * 48 + 48)
    return row.minY >= max(statusBottom, 2 * max(leading, trailing))
      && row.maxY <= dockTop
  }
}

private struct MiddleRow: ViewModifier {
  let space: DisplaySpace
  @State private var clear = false
  func body(content: Content) -> some View {
    content
      .padding(.leading, clear ? -space.leading : 0)
      .padding(.trailing, clear ? -space.trailing : 0)
      .onGeometryChange(for: Bool.self) { g in
        space.freeOfDock(g.frame(in: .global))
      } action: {
        clear = $0
      }
  }
}

extension View {
  func useClearWidth(_ space: DisplaySpace) -> some View { modifier(MiddleRow(space: space)) }
}

extension EnvironmentValues {
  @Entry var displaySpace = DisplaySpace()
}

struct ShelfEdge: ViewModifier {
  @Environment(\.displaySpace) private var space
  let discover: Bool
  @ViewBuilder func body(content: Content) -> some View {
    if space.sideRail {
      content.scrollClipDisabled()
    } else {
      content.mask {
        LinearGradient(
          stops: [
            .init(color: .black, location: discover ? 0.94 : 0.985),
            .init(color: .clear, location: 1),
          ], startPoint: .leading, endPoint: .trailing
        )
        .padding(.trailing, discover ? 0 : 10)
      }
    }
  }
}
