import SwiftUI
import TVHubGlass

struct Hero: View {
  @Environment(Screening.self) private var model
  @Environment(\.dynamicTypeSize) private var type
  let title: Title
  let height: CGFloat
  let detailed: Bool
  let dismissible: Bool
  var bleed = EdgeInsets()
  var headerLift: CGFloat = 0
  var compactActions = false
  var space = DisplaySpace()
  @State private var storage = false
  @State private var miniActions = false
  @State private var listings = false
  private var hasListings: Bool {
    model.shelves.capabilities?.contains("providers") == true
      && (title.trakt != nil || title.offers?.isEmpty == false)
  }
  @State private var width: CGFloat = 380

  private var resuming: Bool { model.position(title) > 0 && model.position(title) < 1 }
  private var timeLabel: String {
    guard resuming else { return title.runtime }
    let minutes = model.remaining(title)
    return (minutes >= 60 ? "\(minutes / 60)h " : "") + "\(minutes % 60)m left"
  }

  var body: some View {
    // Keep the source and transfer size above the horizontal hinge, including
    // when the progress bar is visible. Longer descriptions can still scroll.
    let shortPanel = detailed && !dismissible && height < 460
    VStack(alignment: .leading, spacing: 0) {
      HStack {
        if dismissible {
          GlassIconButton("Close details", symbol: "chevron.down", size: 44) {
            model.showDetail = false
          }
          Spacer()
        }
        GlassConnectionButton(status: model.route) { model.showConnection = true }
      }
      .padding(.top, dismissible ? 12 : 4)
      .padding(.bottom, headerLift)
      Spacer(minLength: shortPanel ? 22 : (detailed && height > 460 ? 148 : 71))
      VStack(alignment: .leading, spacing: detailed && !shortPanel ? 17 : 12) {
        if detailed {
          wordmark
        } else {
          Button(action: details) { wordmark }
            .buttonStyle(.plain)
            .accessibilityLabel(title.name)
        }
        metadata
        if detailed {
          if !title.synopsis.isEmpty {
            Text(title.synopsis)
              .font(.subheadline)
              .lineSpacing(3)
              .foregroundStyle(.white.opacity(0.86))
              .fixedSize(horizontal: false, vertical: true)
              .frame(maxWidth: .infinity, alignment: .leading)
              .useClearWidth(space)
          }
          if resuming {
            ProgressView(value: model.position(title))
              .tint(.white).accessibilityLabel("Watched")
          }
        }
        let minimumRowWidth: CGFloat =
          compactActions ? (resuming ? 285 : 230) : (resuming ? 452 : 395)
        let stack = type >= .xxLarge || width < minimumRowWidth + (model.linked ? 54 : 0)
        let layout =
          stack
          ? AnyLayout(VStackLayout(alignment: .leading, spacing: 10))
          : AnyLayout(HStackLayout(spacing: 10))
        layout {
          primary
          actions
        }
        if detailed && model.hasMiniActions(title) {
          Button("On the Mini", systemImage: "macmini") { miniActions = true }
            .font(.subheadline.weight(.medium)).buttonStyle(.plain).frame(minHeight: 44)
        }
        if let error = model.prioritizeErrors[title.id] {
          Text(error)
            .font(.footnote)
            .foregroundStyle(.orange)
        }
        if title.ready || downloads.files[title.id] != nil || missing {
          Button {
            if !missing && job == nil && !damaged {
              storage = true
            } else if missing {
              downloads.panel = .streamIssue(title, .unavailable)
            } else if job != nil || damaged {
              downloads.panel = .manage(title)
            } else {
              model.showConnection = true
            }
          } label: {
            Label(
              downloads.subtitle(title),
              systemImage: local
                ? "iphone"
                : missing || damaged
                  ? "exclamationmark.triangle" : job != nil ? "arrow.down.circle" : "macmini"
            )
            .font(.footnote.weight(.medium))
            .foregroundStyle(local ? Color.mint : Color.white.opacity(0.82))
          }
          .buttonStyle(.plain)
        }
        if detailed && (title.ready || local), hasListings {
          Button("Where to watch in Italy", systemImage: "globe.europe.africa") { listings = true }
            .font(.subheadline.weight(.medium)).buttonStyle(.plain).frame(minHeight: 44)
        }
        if detailed, model.linked, let key = model.activityKey(title) {
          TraktDetails(title: title, key: key).padding(.top, 4)
        }
      }
      .padding(.bottom, shortPanel ? 12 : (detailed ? 29 : 5))
    }
    .padding(.horizontal, detailed ? 25 : 18)
    .frame(maxWidth: .infinity, minHeight: height + headerLift, alignment: .leading)
    .sheet(isPresented: $miniActions) { MiniActionsSheet(title: title) }
    .sheet(isPresented: $storage) {
      StoragePanel(title: title, space: space, transfer: transfer)
    }
    .sheet(isPresented: $listings) { ProviderPanel(title: title, space: space) }
    .onGeometryChange(for: CGFloat.self) {
      $0.size.width
    } action: {
      width = $0
    }
    .background {
      ZStack {
        Artwork(title: title)
        LinearGradient(
          stops: [
            .init(color: .black.opacity(0.17), location: 0),
            .init(color: .clear, location: 0.26),
            .init(color: .black.opacity(detailed ? 0.40 : 0.21), location: 0.41),
            .init(color: .black.opacity(detailed ? 0.83 : 0.64), location: 0.68),
            .init(color: .black.opacity(detailed ? 0.94 : 0.82), location: 1),
          ], startPoint: .top, endPoint: .bottom)
      }
      .mask {
        LinearGradient(
          stops: [
            .init(color: .black, location: detailed ? 0.87 : 0.80),
            .init(color: .clear, location: 1),
          ],
          startPoint: .top, endPoint: .bottom)
      }
      .mask {
        if detailed && !dismissible {
          LinearGradient(
            stops: [
              .init(color: .black, location: 0.76),
              .init(color: .clear, location: 1),
            ],
            startPoint: .leading, endPoint: .trailing)
        } else {
          Color.black
        }
      }
      .padding(.trailing, -bleed.trailing)
      .padding(.leading, -bleed.leading)
      .padding(.top, headerLift - bleed.top)
    }
    .id(title.id)
  }

  private var wordmark: some View {
    let length = min(max(0, width - 48), detailed ? (height < 440 ? 205.0 : 285.0) : 232.0)
    return Artwork(title: title, kind: .logo)
      .frame(width: length, height: length * 310 / 800)
      .padding(.vertical, -length * 0.035)
  }

  private var metadata: some View {
    let detail = [title.episode, title.episodeTitle, title.year, timeLabel]
      .compactMap { $0 }.filter { !$0.isEmpty }
      .joined(separator: "  ·  ")
    let catalogue = model.tab == .search || model.tab == .discover
    let line = catalogue ? title.metadata : detail.isEmpty ? title.availability : detail
    let origin = resuming ? model.snapshot.activity?.progress[title.id]?.source : nil
    return Text([line, origin].compactMap { $0 }.joined(separator: "  ·  "))
      .font(.subheadline.weight(.medium)).foregroundStyle(.white.opacity(0.92))
      .shadow(color: .black.opacity(0.65), radius: 5)
  }

  private var downloads: Downloads { model.downloads }
  private var local: Bool { downloads.ready(title) }
  private var damaged: Bool { downloads.damaged.contains(title.id) }
  private var missing: Bool { !local && downloads.missing.contains(title.id) }
  private var job: Transfer? { downloads.jobs[title.id] }

  @ViewBuilder private var primary: some View {
    if !local && !title.ready && !missing && hasListings {
      GlassIconButton("Where to watch", symbol: "tv", size: 50) { listings = true }
    } else if compactActions && !missing && (local || title.ready) {
      let label = resuming && model.linked ? "Resume" : (local ? "Play" : "Stream")
      Button {
        model.start(title, streamOnly: !local)
      } label: {
        Image(systemName: "play.fill").font(.title3.bold()).foregroundStyle(.black)
          .frame(width: 50, height: 50).background(.white, in: .circle)
      }.buttonStyle(.plain).accessibilityLabel(label)
    } else if local {
      GlassPlayButton(resuming && model.linked ? "Resume" : "Play") { model.start(title) }
    } else if missing {
      GlassPlayButton("View Downloads", symbol: "arrow.down.circle") { downloads.panel = .library }
    } else if title.ready {
      GlassPlayButton(resuming && model.linked ? "Resume" : "Stream") {
        model.start(title, streamOnly: true)
      }
    } else {
      Label(title.availability, systemImage: title.icon)
        .font(.headline).frame(minHeight: 48)
    }
  }

  private func transfer() {
    if local {
      downloads.panel = .remove(title)
    } else if damaged || job != nil {
      downloads.panel = .manage(title)
    } else {
      downloads.start(title)
    }
  }

  private func progressRing(_ job: Transfer) -> some View {
    ZStack {
      Circle().stroke(.white.opacity(0.28), lineWidth: 2)
      Circle().trim(from: 0, to: CGFloat(job.percent) / 100)
        .stroke(.white, style: StrokeStyle(lineWidth: 2, lineCap: .round))
        .rotationEffect(.degrees(-90))
    }
    .allowsHitTesting(false)
    .accessibilityHidden(true)
  }

  @ViewBuilder private var transferButton: some View {
    let name = local ? "Downloaded" : damaged ? "Repair" : "Download"
    let symbol =
      local ? "checkmark.circle.fill" : damaged ? "exclamationmark.triangle" : "arrow.down.circle"
    if let job {
      let icon = job.phase == .receiving ? "pause.fill" : "ellipsis"
      Group {
        if compactActions {
          GlassIconButton("Manage download", symbol: icon, size: 44, action: transfer)
            .overlay { progressRing(job).frame(width: 32, height: 32) }
        } else {
          Button(action: transfer) {
            HStack(spacing: 8) {
              progressRing(job).frame(width: 21, height: 21)
                .overlay { Image(systemName: icon).font(.caption2) }
              Text("\(job.percent)%").monospacedDigit()
            }.font(.headline).frame(minHeight: 28)
          }
          .buttonStyle(.glass).buttonBorderShape(.capsule).controlSize(.large)
          .accessibilityLabel("Manage download")
        }
      }
      .accessibilityValue("\(job.status), \(job.percent) percent")
    } else if compactActions {
      GlassIconButton(name, symbol: symbol, size: 44, action: transfer)
        .foregroundStyle(local ? Color.mint : Color.white)
    } else {
      Button(action: transfer) {
        Label(name, systemImage: symbol)
          #if os(iOS)
          .foregroundStyle(local ? Color.mint : Color.white)
          #endif
          .font(.headline).frame(minHeight: 28)
      }
      #if os(macOS)
      .buttonStyle(.bordered).buttonBorderShape(.capsule).controlSize(.large)
      #else
      .buttonStyle(.glass).buttonBorderShape(.capsule).controlSize(.large)
      #endif
    }
  }

  private var canPrioritize: Bool {
    !local && !title.ready && !missing
      && (title.queued || title.status == "Source unavailable")
      && (title.id.hasPrefix("e-") || title.id.hasPrefix("m-"))
      && model.shelves.capabilities?.contains("prioritize") == true
  }

  private var actions: some View {
    HStack(spacing: 10) {
      if canPrioritize {
        let done = model.isPrioritized(title)
        let busy = model.prioritizing.contains(title.id)
        if compactActions {
          GlassIconButton(
            done ? "Prioritized" : "Download first",
            symbol: done ? "checkmark.circle.fill" : "arrow.up.circle", size: 44
          ) {
            Task { await model.prioritize(title) }
          }
          .foregroundStyle(done ? Color.mint : Color.white)
          .disabled(done || busy)
        } else {
          Button {
            Task { await model.prioritize(title) }
          } label: {
            Label(
              done ? "Prioritized" : "Download first",
              systemImage: done ? "checkmark.circle.fill" : "arrow.up.circle"
            )
            .foregroundStyle(done ? Color.mint : Color.white)
            .font(.headline).frame(minHeight: 28)
          }
          #if os(macOS)
          .buttonStyle(.bordered).buttonBorderShape(.capsule).controlSize(.large)
          #else
          .buttonStyle(.glass).buttonBorderShape(.capsule).controlSize(.large)
          #endif
          .disabled(done || busy)
        }
      }
      if !missing && (title.ready || local || damaged) {
        transferButton
      }
      if !missing && (local || title.ready) && resuming {
        GlassIconButton("Start over", symbol: "arrow.counterclockwise", size: 44) {
          model.start(title, restart: true, streamOnly: !local)
        }
      }
      if model.linked, model.watchKey(title) != nil {
        let saved = model.isSaved(title)
        GlassIconButton(
          saved ? "Remove from Watchlist" : "Add to Watchlist",
          symbol: saved ? "bookmark.fill" : "bookmark", size: 44
        ) {
          model.toggle(title)
        }.accessibilityAddTraits(saved ? .isSelected : [])
      }
      if detailed && (local || title.ready) {
        GlassIconButton("Storage", symbol: "ellipsis", size: 44) { storage = true }
      }
      if !detailed {
        GlassIconButton("Title info", symbol: "info", size: 44, action: details)
      }
    }
  }

  private func details() {
    model.selection[model.tab] = title
    model.showDetail = true
  }
}
