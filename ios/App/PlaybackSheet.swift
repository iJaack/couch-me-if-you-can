import AVKit
import SwiftUI
import TVHubGlass

/// Leave the header inside the clock rail when fully expanded. The content
/// below it can use the sheet's full width, including on the Duo cover.
struct MediaPanel<Actions: View, Content: View>: View {
  @Environment(\.dismiss) private var dismiss
  @Environment(\.dynamicTypeSize) private var type
  let space: DisplaySpace
  let title: String
  var height: CGFloat = 342
  var back: (() -> Void)? = nil
  @ViewBuilder var actions: () -> Actions
  @ViewBuilder var content: () -> Content
  @State private var expanded = false

  private var detent: Binding<PresentationDetent> {
    Binding(
      get: { expanded || type.isAccessibilitySize ? .large : .height(height) },
      set: { expanded = $0 == .large })
  }

  var body: some View {
    GeometryReader { sheet in
      let raised =
        space.sideRail
        && (detent.wrappedValue == .large || sheet.size.height > space.frame.height * 0.75)
      VStack(spacing: 0) {
        HStack(spacing: 10) {
          if let back {
            GlassIconButton("Back to playback", symbol: "chevron.left", size: 44, action: back)
          }
          Text(title).font(.title2.bold()).lineLimit(2).minimumScaleFactor(0.7)
            .accessibilityAddTraits(.isHeader)
          Spacer(minLength: 0)
          actions()
          GlassIconButton("Done", symbol: "checkmark", size: 44) { dismiss() }
        }
        .padding(.leading, raised ? space.leading : 0)
        .padding(.trailing, raised ? space.trailing : 0)
        .padding(.horizontal, 22)
        .padding(.top, 25).padding(.bottom, 17)
        .frame(
          minHeight: raised ? max(space.statusBottom, 2 * max(space.leading, space.trailing)) : 0)
        ScrollView {
          VStack(alignment: .leading, spacing: 17) { content() }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 22).padding(.bottom, 25)
        }.scrollBounceBehavior(.basedOnSize)
      }
      .frame(width: sheet.size.width, height: sheet.size.height, alignment: .top)
    }
    .ignoresSafeArea(.container, edges: space.sideRail ? .horizontal : [])
    .presentationDetents([.height(height), .large], selection: detent)
    .presentationDragIndicator(.visible)
  }
}

struct PlaybackSheet: View {
  @Environment(Screening.self) private var model
  @Environment(\.dynamicTypeSize) private var type
  let space: DisplaySpace
  let title: Title
  let tracks: MediaTracks
  let next: Title?
  let advance: (Title) -> Void
  @State private var menu: TrackKind?
  @State private var connection = false
  @State private var output =
    AVAudioSession.sharedInstance().currentRoute.outputs.first?.portName ?? "iPhone"

  var body: some View {
    MediaPanel(
      space: space, title: menu == nil ? "Playback" : menu == .audio ? "Audio" : "Subtitles",
      height: menu == nil ? (next == nil ? 245 : 342) : 371,
      back: menu == nil ? nil : { menu = nil }
    ) {
      if menu == nil && model.playbackFile == nil {
        GlassIconButton(
          "Player connection", symbol: model.route == .disconnected ? "wifi.slash" : "network",
          size: 44
        ) { connection = true }
      }
    } content: {
      if let menu { choices(menu) } else { overview }
    }
    .sheet(isPresented: $connection) { RouteSheet() }
    .onReceive(NotificationCenter.default.publisher(for: AVAudioSession.routeChangeNotification)) {
      _ in
      output = AVAudioSession.sharedInstance().currentRoute.outputs.first?.portName ?? "iPhone"
    }
  }

  private var overview: some View {
    let layout =
      type.isAccessibilitySize
      ? AnyLayout(VStackLayout(spacing: 12)) : AnyLayout(HStackLayout(spacing: 12))
    return Group {
      layout {
        if tracks.options[.audio] != nil { option(.audio, "Audio", "waveform") }
        if tracks.options[.subtitles] != nil { option(.subtitles, "Subtitles", "captions.bubble") }
        VStack(spacing: 5) {
          RoutePicker().frame(width: 46, height: 40)
          Text(output).font(.subheadline.weight(.semibold)).lineLimit(1).minimumScaleFactor(0.8)
        }.frame(maxWidth: .infinity, minHeight: 88).panelSurface()
      }
      if let next {
        Text("Next episode").font(.headline)
        Button {
          advance(next)
        } label: {
          HStack(spacing: 12) {
            if !type.isAccessibilitySize {
              Artwork(title: next, kind: .thumbnail).frame(width: 84, height: 57).clipShape(
                .rect(cornerRadius: 13))
            }
            VStack(alignment: .leading, spacing: 5) {
              Text(
                [next.episode ?? "", next.runtime].filter { !$0.isEmpty }.joined(separator: "  ·  ")
              )
              .font(.caption.weight(.medium)).foregroundStyle(.secondary)
              Text(next.episodeTitle ?? next.name).font(.subheadline.weight(.semibold))
            }
            Spacer()
            Image(systemName: "play.fill").padding(.trailing, 8)
          }.padding(9).panelSurface()
        }.buttonStyle(.plain).accessibilityLabel("Play next episode, \(next.episode ?? next.name)")
      } else if title.episode != nil {
        Label("No further episodes available", systemImage: "checkmark.circle").font(.subheadline)
          .foregroundStyle(.secondary)
      } else if tracks.options[.subtitles] == nil {
        Text("This copy has no selectable subtitles.").font(.footnote).foregroundStyle(.secondary)
      }
    }
  }

  private func option(_ kind: TrackKind, _ label: String, _ symbol: String) -> some View {
    Button {
      menu = kind
    } label: {
      VStack(spacing: 10) {
        Image(systemName: symbol).font(.system(size: 24, weight: .medium)).frame(height: 27)
        Text(tracks.name(kind)).font(.subheadline.weight(.semibold)).lineLimit(2)
          .minimumScaleFactor(0.82)
      }.frame(maxWidth: .infinity, minHeight: 88).contentShape(.rect).panelSurface()
    }.buttonStyle(.plain).accessibilityLabel(label).accessibilityValue(tracks.name(kind))
  }

  @ViewBuilder private func choices(_ kind: TrackKind) -> some View {
    VStack(spacing: 0) {
      ForEach(tracks.options[kind] ?? []) { choice in
        let selected = tracks.current[kind] == choice.id
        if choice.id != tracks.options[kind]?.first?.id { Divider().padding(.leading, 50) }
        Button {
          tracks.select(choice, kind: kind, title: title, model: model)
        } label: {
          HStack(spacing: 13) {
            Image(
              systemName: kind == .audio
                ? "waveform" : choice.id == "off" ? "minus.circle" : "captions.bubble"
            ).frame(width: 23)
            Text(choice.name)
            Spacer()
            if selected { Image(systemName: "checkmark").fontWeight(.semibold) }
          }.padding(.horizontal, 17).frame(minHeight: 54).contentShape(.rect)
        }.buttonStyle(.plain).accessibilityAddTraits(selected ? .isSelected : [])
      }
    }.panelSurface()
    Text(tracks.warning ?? "Applies to \(title.name) whenever this track is available.")
      .font(.footnote).foregroundStyle(.white.opacity(0.8)).padding(.horizontal, 9)
  }
}

extension View {
  func panelSurface() -> some View { background(.white.opacity(0.09), in: .rect(cornerRadius: 22)) }
}

private struct RoutePicker: UIViewRepresentable {
  func makeUIView(context: Context) -> AVRoutePickerView {
    let view = AVRoutePickerView()
    view.tintColor = .white
    view.activeTintColor = .systemBlue
    view.prioritizesVideoDevices = true
    return view
  }
  func updateUIView(_ uiView: AVRoutePickerView, context: Context) {}
}
