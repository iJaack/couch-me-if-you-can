import SwiftData
#if os(iOS)
import BackgroundTasks
#endif
import SwiftUI
import TVHubGlass

@main
struct TVHubApp: App {
  #if os(macOS)
  @State private var model = Screening()

  init() {
    MacServer.handleCommandLine()
  }
  #endif

  var body: some Scene {
    #if os(macOS)
    Window("Couch Me If You Can", id: "main") {
      RootView(model: model).frame(minWidth: 640, minHeight: 450)
    }
    .defaultSize(width: 1020, height: 680)
    .modelContainer(for: LocalLibrary.self)

    Settings {
      RouteSheet(settings: true)
        .environment(model)
        .preferredColorScheme(.dark)
        .frame(width: 490, height: 490)
    }

    Window("Server Dashboard", id: "server-dashboard") {
      ServerDashboard()
        .preferredColorScheme(.dark)
    }
    .defaultSize(width: 870, height: 590)
    .defaultLaunchBehavior(.suppressed)
    .restorationBehavior(.disabled)
    #else
    WindowGroup { RootView() }
      .modelContainer(for: LocalLibrary.self)
      .backgroundTask(.appRefresh(MiniReadiness.taskID)) {
        await MiniReadiness.shared.backgroundRefresh()
      }
    #endif
  }
}

struct RootView: View {
  @Environment(\.modelContext) private var context
  @Environment(\.scenePhase) private var phase
  #if os(macOS)
  let model: Screening
  #else
  @State private var model = Screening()
  #endif

  var body: some View {
    #if os(macOS)
    @Bindable var model = model
    #endif
    Group {
      if !model.loaded {
        ProgressView()
      } else if model.choosingProfile {
        #if os(iOS)
        VStack(spacing: 24) {
          Text("Who’s watching?").font(.largeTitle.bold())
          ForEach(["Jaack", "Alexa"], id: \.self) { name in
            Button {
              UserDefaults.standard.set(name.lowercased(), forKey: Screening.viewerKey)
              model = Screening()
            } label: {
              Label(name, systemImage: "person.crop.circle").frame(minWidth: 180, minHeight: 52)
            }.buttonStyle(.glass)
          }
        }
        #endif
      } else if model.client == nil || model.repairing {
        PairView()
          .safeAreaInset(edge: .bottom) {
            if model.repairing {
              Button("Cancel pairing") {
                model.repairing = false
                model.notice = nil
              }
              .buttonStyle(.glass).disabled(model.busy)
            }
          }
      } else {
        ZStack {
          let showMovie = model.playing != nil && !model.inPicture && model.livePlayback == nil
          if let live = model.livePlayback {
            LiveStreamPlayer(initial: live.initial, channels: live.channels)
              .accessibilityAddTraits(.isModal)
          } else {
            GlassDock(selection: $model.tab) { tab in
              Browser(tab: tab)
                .accessibilityHidden(showMovie)
              #if os(iOS)
                .toolbar(showMovie ? .hidden : .automatic, for: .tabBar)
              #endif
            }
            .opacity(showMovie ? 0 : 1)
            .accessibilityHidden(showMovie)
            .allowsHitTesting(!showMovie)
          }
          if let playing = model.playing {
            Player(title: playing)
              .id(playing.id)
              .background(Color.black.ignoresSafeArea())
              .opacity(showMovie ? 1 : 0)
              .allowsHitTesting(showMovie)
              .accessibilityElement(children: .contain)
              .accessibilityAddTraits(showMovie ? .isModal : [])
              .accessibilityHidden(!showMovie)
          }
        }
      }
    }
    .environment(model)
    .preferredColorScheme(.dark)
    .tint(.white)
    .task(id: ObjectIdentifier(model)) { await model.restore(using: context) }
    .task(id: phase) {
      while phase == .active && !Task.isCancelled {
        let delay = model.route == .disconnected || model.syncStatus == nil ? 30 : 6
        do { try await Task.sleep(for: .seconds(delay)) } catch { break }
        await model.maintainConnection()
      }
    }
    .task(id: phase) {
      while phase == .active && !Task.isCancelled {
        await MiniReadiness.shared.check(client: model.client)
        do { try await Task.sleep(for: .seconds(20)) } catch { break }
      }
    }
    .onChange(of: model.syncStatus) { _, value in
      if let value { AccessibilityNotification.Announcement(value).post() }
    }
    .onChange(of: model.downloads.path) { old, path in
      if path == .offline {
        model.route = .disconnected
        model.connectionError = .offline
        model.notice = HubError.offline.localizedDescription
      } else if old == .offline && model.loaded {
        Task { await model.refresh() }
      }
    }
    .onChange(of: phase) { _, value in
      if value == .active, model.loaded, model.playing == nil {
        Task { await model.refresh() }
      } else if value == .background {
        model.persist()
        #if os(iOS)
        MiniReadiness.shared.schedule()
        #endif
      }
    }
  }
}

/// Work in the local safe area. The fold can move when the window or rail changes.
struct Panels {
  let width: CGFloat
  let height: CGFloat
  var vertical: CGRect?
  var horizontal: CGRect?

  init(_ geometry: GeometryProxy) {
    width = geometry.size.width
    height = geometry.size.height
    #if os(iOS)
    if #available(iOS 27.1, *), let gap = geometry.reservedRegions(kind: .division).first?.frame {
      if gap.height > gap.width { vertical = gap } else { horizontal = gap }
    }
    #endif
  }

  var wide: Bool { vertical != nil || (width >= 730 && horizontal == nil) }
  // Measure the whole window, since an open Duo can have a narrow detail column.
  var compactActions: Bool { !wide && horizontal == nil && min(width, height) < 580 }
  var leadingWidth: CGFloat { vertical?.minX ?? width * 0.53 }
  var gutter: CGFloat { vertical?.width ?? 18 }
}

private struct Browser: View {
  let tab: GlassDestination
  @Environment(Screening.self) private var model
  @State private var service = "netflix"
  @State private var shelfID: String?
  @State private var inlineDetails = false
  @FocusState private var searching: Bool

  @Environment(\.dynamicTypeSize) private var type

  private var connectionStatus: GlassConnectionButton.Status {
    #if os(macOS)
    if MacHost.detected { return .hosting }
    #endif
    return model.route
  }

  private var selected: Title? {
    if tab == .home { return model.homeFeature }
    let candidates: [Title] =
      switch tab {
      case .search: model.results
      case .discover: model.shelves.recommendedRows.flatMap(\.titles)
      case .library: model.libraryTitles + model.privateSaves + model.downloads.titles
      case .home: []
      }
    if let current = model.selection[tab], let match = candidates.first(where: { $0 == current }) {
      return tab == .library ? model.playable(match) : match
    }
    if tab == .library, let first = candidates.first { return model.playable(first) }
    return candidates.first
  }

  var body: some View {
    GeometryReader { geo in
      let panels = Panels(geo)
      let current = selected
      let inline = panels.wide || panels.horizontal != nil
      let presentsDetail =
        current != nil && (model.playing == nil || model.inPicture) && !inline && model.showDetail
        && model.tab == tab
      ZStack {
        Color.black.ignoresSafeArea()
        if let current {
          Artwork(title: current)
            .blur(radius: 56, opaque: true)
            .overlay(.black.opacity(0.88))
            .ignoresSafeArea()
            .allowsHitTesting(false)
        }
        if model.showGuide && model.tab == tab {
          let guide = LiveGuide(space: DisplaySpace(geo)) { model.showGuide = false }
          if let split = panels.vertical {
            HStack(spacing: split.width) {
              preview(current, height: panels.height).frame(width: split.minX)
              guide
            }
          } else if let fold = panels.horizontal {
            VStack(spacing: fold.height) {
              preview(current, height: fold.minY, bleed: geo.safeAreaInsets).frame(
                height: fold.minY)
              guide
            }
          } else {
            guide
          }
        } else if tab == .home && current == nil && model.shelves.streaming?.services.isEmpty != false {
          ContentUnavailableView {
            Label(model.busy ? "Loading library" : "No titles yet", systemImage: "play.tv")
          } description: {
            Text(model.notice ?? "Your TV Hub shelves will appear here.")
          } actions: {
            Button("Refresh") { Task { await model.refresh() } }.disabled(model.busy).buttonStyle(
              .glass)
            GlassConnectionButton(status: connectionStatus) { model.showConnection = true }
            #if os(iOS)
            profileButton
            #endif
          }
        } else if panels.wide {
          HStack(spacing: panels.gutter) {
            preview(current, height: panels.height).frame(width: panels.leadingWidth)
            shelves(compact: false, height: panels.height)
          }
        } else if let fold = panels.horizontal {
          VStack(spacing: fold.height) {
            preview(current, height: fold.minY, bleed: geo.safeAreaInsets).frame(height: fold.minY)
            shelves(compact: false, height: panels.height - fold.maxY)
          }
        } else {
          shelves(
            compact: true, height: panels.height, bleed: geo.safeAreaInsets, width: panels.width,
            compactActions: panels.compactActions, space: DisplaySpace(geo)
          )
          .opacity(presentsDetail ? 0 : 1)
        }
      }
      .onChange(of: model.tab) { model.showGuide = false }
      .onChange(of: inline, initial: true) { _, value in inlineDetails = value }
      .sheet(
        isPresented: Binding(
          get: { presentsDetail },
          set: {
            // SwiftUI can dismiss the old sheet after rotation. Consult the live
            // layout, not the portrait GeometryProxy captured by that sheet.
            if !$0 && (model.playing == nil || model.inPicture) && model.tab == tab
              && !inlineDetails
            {
              model.showDetail = false
            }
          })
      ) {
        if let current {
          GeometryReader { sheet in
            feature(
              current, height: sheet.size.height, isSheet: true, bleed: sheet.safeAreaInsets,
              compactActions: panels.compactActions, space: DisplaySpace(geo)
            )
            .background(.black)
            .presentScreening(active: true)
          }
    #if os(iOS)
          .presentationDragIndicator(.hidden)
    #endif
        }
      }
      .presentScreening(active: model.tab == tab && !presentsDetail)
    }
    .task(id: model.criteria) {
      if tab == .search { await model.search(reuse: true) }
    }
    .task {
      if tab == .discover { await model.loadRecommendations() }
    }
  }

  @ViewBuilder private func preview(
    _ title: Title?, height: CGFloat, bleed: EdgeInsets = EdgeInsets()
  ) -> some View {
    if let title {
      feature(title, height: height, isSheet: false, bleed: bleed)
    } else {
      GlassConnectionButton(status: connectionStatus) { model.showConnection = true }
        .padding(.horizontal, 25).padding(.top, 4 - Self.headerLift(bleed))
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }
  }

  private var searchField: some View {
    @Bindable var model = model
    return GlassSearchField("Title, year or IMDb ID", query: $model.query, focus: $searching)
      .onAppear { if model.tab == .search && model.query.isEmpty { searching = true } }
  }

  @ViewBuilder
  private func header(compact: Bool, aligned: Bool) -> some View {
    let heading = Text(tab.rawValue).font(.largeTitle.bold()).accessibilityAddTraits(.isHeader)
    let connection = GlassConnectionButton(status: connectionStatus) { model.showConnection = true }
    if aligned && tab == .search {
      HStack(spacing: 14) {
        searchField
        connection
      }
    } else if compact {
      ViewThatFits(in: .horizontal) {
        HStack(spacing: 14) {
          heading.fixedSize()
          Spacer(minLength: 0)
          connection.fixedSize()
        }
        VStack(alignment: .leading, spacing: 8) {
          heading
          connection
        }
      }
    } else {
      heading
    }
  }

  private func feature(
    _ title: Title, height: CGFloat, isSheet: Bool, bleed: EdgeInsets = EdgeInsets(),
    compactActions: Bool = false, space: DisplaySpace = DisplaySpace()
  ) -> some View {
    // Let the tabletop header use the free space beside the status cluster.
    // Expand the scroll view too so the whole button still accepts taps.
    let lift = isSheet ? 0 : Self.headerLift(bleed)
    return ScrollView {
      Hero(
        title: title, height: height, detailed: true, dismissible: isSheet, bleed: bleed,
        headerLift: lift, compactActions: compactActions, space: space)
    }
    .scrollClipDisabled(space.sideRail)
    .scrollBounceBehavior(.basedOnSize)
    .scrollIndicators(.hidden)
    .padding(.top, -lift)
    .id(title.id)
  }

  private func shelves(
    compact: Bool, height: CGFloat, bleed: EdgeInsets = EdgeInsets(), width: CGFloat = 0,
    compactActions: Bool = false, space: DisplaySpace = DisplaySpace()
  )
    -> some View
  {
    @Bindable var model = model
    // On the open Duo, leave the trailing status cluster to the system.
    let lift = compact ? Self.headerLift(bleed) : 0
    let aligned = tab != .home && lift > 0 && width >= 580 && type < .xxLarge
    var backdrop = bleed
    backdrop.top -= lift
    return ScrollView {
      LazyVStack(alignment: .leading, spacing: tab == .search ? 15 : 22) {
        if compact && tab == .home, let hero = model.homeFeature {
          Hero(
            title: hero, height: min(max(height * 0.525, 303), 450) + lift,
            detailed: false, dismissible: false, bleed: backdrop,
            compactActions: compactActions, space: space
          )
          .id("feature")
        } else if tab != .home || compact {
          header(compact: compact, aligned: aligned)
            .frame(minHeight: 50)
            .padding(.horizontal, 18)
            .padding(.trailing, aligned ? 126 : 0)
        }
        if tab == .home && !model.shelves.up.isEmpty {
          shelf("Up Next", titles: model.shelves.up.unique, compact: compact)
        }
        if tab == .home {
          if !model.continuing.isEmpty {
            shelf("Continue Watching", titles: model.continuing, landscape: true, compact: compact)
          }
          if let data = model.shelves.streaming, !data.services.isEmpty {
            streamingShelves(data, compact: compact)
          }
        }
        if tab == .library {
          if let movies = model.shelves.movies, !movies.isEmpty {
            shelf("Movies", titles: movies, compact: compact)
          }
          if let episodes = model.shelves.episodes, !episodes.isEmpty {
            shelf("Episodes", titles: episodes, compact: compact)
          }
        }
        #if os(iOS)
        if tab == .home || tab == .library {
          profileButton.padding(.horizontal, 18)
        }
        #endif
        if (tab == .library || tab == .home)
          && model.shelves.capabilities?.contains("guide") == true
        {
          Button {
            model.showGuide = true
          } label: {
            HStack(spacing: 10) {
              Label("TV & live guide", systemImage: "tv")
              Image(systemName: "chevron.right").font(.caption.bold()).foregroundStyle(.secondary)
            }.font(.headline).frame(minHeight: 44)
          }.buttonStyle(.plain).padding(.horizontal, 18)
        }
        if tab == .library, model.linked {
          ScrollView(.horizontal) {
            HStack(spacing: 8) {
              ForEach(LibrarySection.allCases, id: \.self) { section in
                let selected = model.librarySection == section
                Button(section.rawValue) {
                  model.librarySection = section
                  model.selection[.library] = nil
                  model.showDetail = false
                }
                .font(.subheadline.weight(.semibold))
                .frame(minHeight: 44)
                .padding(.horizontal, 15)
                .background(selected ? Color.white : .white.opacity(0.10), in: Capsule())
                .foregroundStyle(selected ? .black : .white)
                .accessibilityAddTraits(selected ? .isSelected : [])
              }
            }.padding(.horizontal, 18)
          }.scrollIndicators(.hidden)
          Button {
            model.showSync = true
          } label: {
            Label(
              model.syncStatus ?? "Synced with Trakt",
              systemImage: model.syncStatus == nil
                ? "checkmark.circle" : "arrow.triangle.2.circlepath"
            )
            .font(.subheadline.weight(.medium)).frame(minHeight: 44)
          }.padding(.horizontal, 18)
        }
        if (tab == .library && (!model.linked || model.librarySection == .downloads))
          || (tab == .home && (!model.downloads.titles.isEmpty || model.downloads.path == .offline))
        {
          Button {
            model.downloads.panel = .library
          } label: {
            HStack(spacing: 8) {
              Label("Downloads", systemImage: "arrow.down.circle").font(.title3.bold())
              Image(systemName: "chevron.right").font(.subheadline.bold()).foregroundStyle(
                .secondary)
            }.frame(minHeight: 44)
          }.buttonStyle(.plain).padding(.horizontal, 18)
          if !model.downloads.titles.isEmpty {
            ScrollView(.horizontal) {
              LazyHStack(spacing: 12) {
                ForEach(model.downloads.titles) { title in
                  tile(title, compact: compact, landscape: false).frame(width: compact ? 114 : 105)
                }
              }.padding(.horizontal, 18)
            }.scrollIndicators(.hidden)
          }
        }
        if let notice = model.notice {
          VStack(alignment: .leading, spacing: 6) {
            Label("Library out of date", systemImage: "exclamationmark.triangle").font(.headline)
            Text(notice).font(.subheadline)
            if model.connectionError == .expired {
              Button("Pair again") { model.repairing = true }.buttonStyle(.glass).disabled(
                model.busy)
            } else {
              Button("Retry") { Task { await model.refresh() } }.buttonStyle(.glass).disabled(
                model.busy)
            }
          }.padding(.horizontal, 18)
        }
        if (tab == .home || tab == .library),
          let health = model.shelves.health, health.degraded, let message = health.message
        {
          VStack(alignment: .leading, spacing: 6) {
            Label(health.heading, systemImage: "exclamationmark.triangle")
              .font(.headline)
              .foregroundStyle(.orange)
            Text(message).font(.subheadline)
            Button("Refresh") { Task { await model.refresh() } }.buttonStyle(.glass).disabled(
              model.busy)
          }.padding(.horizontal, 18)
        }
        if tab == .home {
          if let releases = model.shelves.releases, !releases.isEmpty {
            shelf("New episodes", titles: releases.unique, compact: compact)
          }
          if !model.watchlist.isEmpty {
            shelf("Watchlist", titles: model.watchlist.unique, compact: compact)
          }
          if !model.shelves.ready.isEmpty {
            shelf("Ready to Watch", titles: model.shelves.ready.unique, compact: compact)
          }
          if !model.shelves.discover.isEmpty {
            shelf("For You", titles: model.shelves.discover.unique, compact: compact)
          }
          #if os(iOS)
          YouTubeShelf()
          #endif
        } else if tab == .discover {
          let rows = model.shelves.recommendedRows
          ForEach(rows) { row in
            shelf(row.heading, titles: row.titles, compact: compact)
          }
          if model.loadingRecommendations {
            ProgressView().frame(maxWidth: .infinity)
          } else if let issue = model.recommendationError {
            VStack(alignment: .leading, spacing: 10) {
              Text(issue)
              Button("Retry recommendations") {
                Task { await model.loadRecommendations(force: true) }
              }
              .buttonStyle(.glass)
            }.padding(.horizontal, 18)
          } else if rows.isEmpty {
            ContentUnavailableView("No recommendations yet", systemImage: "safari")
          }
        } else if tab == .search {
          if !aligned { searchField.padding(.horizontal, 18) }
          Picker("Type", selection: $model.filter) {
            Text("All").tag(SearchKind.all)
            Text("Movies").tag(SearchKind.movie)
            Text("Series").tag(SearchKind.show)
          }.pickerStyle(.segmented).controlSize(.large).padding(.horizontal, 18)
          results(compact: compact)
        } else if model.linked
          && (model.librarySection == .history || model.librarySection == .ratings)
        {
          ActivityLibrary(select: select)
        } else if model.linked && model.librarySection == .downloads {
          if model.downloads.titles.isEmpty {
            ContentUnavailableView(
              "No downloads", systemImage: "arrow.down.circle",
              description: Text("Choose Download on a movie or episode to watch it offline."))
          }
        } else if model.linked && model.librarySection == .watchlist {
          if model.watchlist.isEmpty {
            ContentUnavailableView(
              "Your Watchlist is empty", systemImage: "bookmark",
              description: Text("Use the bookmark on a movie or series to add it here."))
          } else {
            grid(model.watchlist, compact: compact)
          }
          if !model.privateSaves.isEmpty {
            Button {
              model.showImports = true
            } label: {
              Label(
                model.snapshot.importedAccount == model.account
                  ? "Manage iPhone saves" : "Review iPhone saves",
                systemImage: "iphone"
              ).frame(minHeight: 44)
            }.padding(.horizontal, 18)
            grid(model.privateSaves, compact: compact)
          }
        } else if model.libraryTitles.isEmpty && model.downloads.titles.isEmpty {
          ContentUnavailableView(
            "Your library is empty", systemImage: "bookmark",
            description: Text("Choose Download on a movie or episode to watch it offline."))
        } else {
          grid(model.libraryTitles, compact: compact)
        }
      }
      .scrollTargetLayout()
      .padding(.top, aligned ? 24 : compact ? (tab == .home ? 0 : 8) : 18)
      .padding(.bottom, 28)
    }
    .refreshable {
      await model.refresh()
      if tab == .discover { await model.loadRecommendations(force: true) }
      if tab == .search { await model.search() }
    }
    .scrollClipDisabled(space.sideRail)
    .environment(\.displaySpace, space)
    .scrollPosition(id: $shelfID)
    .scrollIndicators(.hidden)
    #if os(iOS)
    .scrollDismissesKeyboard(.immediately)
    #endif
    .padding(.top, tab == .home ? -lift : aligned ? -bleed.top : 0)
  }

  #if os(iOS)
    private var profileButton: some View {
      Button {
        model.chooseProfile()
      } label: {
        Label("Switch Profile · " + model.viewer.capitalized, systemImage: "person.2")
          .frame(minHeight: 44)
      }.buttonStyle(.glass)
        .disabled(model.playing != nil || model.busy)
    }
  #endif

  private static func headerLift(_ bleed: EdgeInsets) -> CGFloat {
    #if os(iOS)
    guard #available(iOS 27.1, *), UIDevice.current.userInterfaceIdiom == .phone,
      bleed.top >= 72
    else { return 0 }
    return bleed.top - 24
    #else
    return 0
    #endif
  }

  @ViewBuilder private func streamingShelves(_ data: Streaming, compact: Bool) -> some View {
    let selected = data.services.contains(service) ? service : data.services[0]
    let charts = data.available(data.charts, on: selected)
    let popular = data.available(data.popular, on: selected)
    let releases = data.available(data.additions, on: selected)
    let names = ["netflix": "Netflix", "prime": "Prime Video", "disney": "Disney+",
                 "apple": "Apple TV", "max": "HBO Max", "now": "NOW", "rai": "RaiPlay",
                 "mediaset": "Mediaset Infinity"]
    ForEach([SearchKind.movie, .show], id: \.self) { kind in
      let suggestions = data.suggestions.filter { $0.category == kind }
      if !suggestions.isEmpty {
        shelf(kind == .movie ? "Suggested Movies" : "Suggested TV Shows",
              titles: suggestions, compact: compact)
      }
    }
    Picker("Streaming service", selection: Binding(get: { selected }, set: { service = $0 })) {
      ForEach(data.services, id: \.self) { key in Text(names[key] ?? key).tag(key) }
    }.pickerStyle(.menu).buttonStyle(.glass).padding(.horizontal, 18)
    ForEach([SearchKind.movie, .show], id: \.self) { kind in
      let ranked = charts.filter { $0.category == kind }
      let official = !ranked.isEmpty
      let titles = Array((official ? ranked : popular.filter { $0.category == kind }).prefix(10))
      let label = (official ? "Top 10 " : "Popular ") + (kind == .movie ? "Movies" : "TV Shows")
      if titles.isEmpty {
        Text(label + " unavailable").foregroundStyle(.secondary).padding(.horizontal, 18)
      } else {
        let source = official ? "Italy · " + (titles.first?.week ?? "") : "Trakt · Available in Italy"
        shelf(label + " · " + source, titles: titles, compact: compact)
      }
    }
    if releases.isEmpty {
      Text("No verified new releases").foregroundStyle(.secondary).padding(.horizontal, 18)
    } else {
      shelf("New Releases", titles: releases, compact: compact)
    }
  }

  private func shelf(_ heading: String, titles: [Title], landscape: Bool = false, compact: Bool)
    -> some View
  {
    VStack(alignment: .leading, spacing: 11) {
      Text(heading)
        .font(.title3.bold())
        .accessibilityAddTraits(.isHeader)
        .padding(.leading, 18)
      ScrollView(.horizontal) {
        LazyHStack(alignment: .top, spacing: 12) {
          ForEach(titles) { title in
            tile(title, compact: compact, landscape: landscape)
              .containerRelativeFrame(.horizontal) { width, _ in
                if tab == .discover {
                  let count: CGFloat = type.isAccessibilitySize ? 2.26 : (width > 550 ? 5.32 : 3.26)
                  return ((width + 18) / count - 12).rounded(.down)
                }
                let count = max(1, ((width + 12) / (landscape ? 164 : 107)).rounded(.down))
                return ((width + 12) / count - 12).rounded(.down)
              }
          }
        }
        .scrollTargetLayout()
      }
      .contentMargins(.horizontal, 18, for: .scrollContent)
      .scrollTargetBehavior(.viewAligned)
      .scrollIndicators(.hidden)
      .modifier(ShelfEdge(discover: tab == .discover))
    }
    .id(heading)
  }

  @ViewBuilder private func results(compact: Bool) -> some View {
    let titles = model.results
    let term = model.criteria.term
    if let warning = model.searchWarning {
      HStack {
        Text(warning).font(.subheadline)
        Button("Retry search") { Task { await model.search() } }.buttonStyle(.glass)
      }.padding(.horizontal, 18)
    }
    if term.isEmpty {
      if titles.isEmpty {
        ContentUnavailableView("Search movies and series", systemImage: "magnifyingglass")
      } else {
        grid(titles, compact: compact)
      }
    } else {
      ForEach(titles) { title in
        Button {
          select(title)
        } label: {
          HStack(spacing: 16) {
            Artwork(title: title, kind: .thumbnail)
              .frame(width: 76, height: 112).clipShape(.rect(cornerRadius: 10))
            VStack(alignment: .leading, spacing: 6) {
              Text(title.name).font(.headline)
              Text(title.metadata).font(.subheadline).foregroundStyle(.secondary)
              Label(
                model.downloads.availability(title),
                systemImage: model.downloads.ready(title) ? "checkmark.circle.fill" : title.icon
              )
              .font(.caption.weight(.medium)).foregroundStyle(
                title.ready ? Color.mint : Color.secondary)
            }
            Spacer(minLength: 0)
            Image(systemName: "chevron.right").font(.footnote.bold()).foregroundStyle(.secondary)
          }
          .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title.name)
        .accessibilityValue(title.metadata + ", " + model.downloads.availability(title))
        .accessibilityAddTraits(!compact && selected == title ? .isSelected : [])
        .padding(.horizontal, 18)
      }
      if let issue = model.searchError {
        VStack(alignment: .leading, spacing: 10) {
          Text(issue)
          Button("Retry search") { Task { await model.loadPage() } }.buttonStyle(.glass)
        }.padding(.horizontal, 18)
      } else if model.hasMore {
        ProgressView().frame(maxWidth: .infinity)
          .task(id: model.nextPage) { await model.loadPage() }
      } else if model.searching {
        ProgressView().frame(maxWidth: .infinity)
      } else if titles.isEmpty {
        ContentUnavailableView.search(text: term)
      }
    }
    Text("Information courtesy of IMDb (https://www.imdb.com). Used with permission.")
      .font(.caption2).foregroundStyle(.secondary).padding(.horizontal, 18)
  }

  private func grid(_ titles: [Title], compact: Bool) -> some View {
    LazyVGrid(columns: [GridItem(.adaptive(minimum: 98), spacing: 12)], spacing: 15) {
      ForEach(titles) { tile($0, compact: compact, landscape: false) }
    }.padding(.horizontal, 18)
  }

  private func select(_ title: Title) {
    searching = false
    model.selection[tab] = title
    model.showDetail = true
  }

  private func tile(_ title: Title, compact: Bool, landscape: Bool) -> some View {
    let isSelected = !compact && selected == title
    let progress = model.position(title)
    return Button {
      select(title)
    } label: {
      VStack(alignment: .leading, spacing: 8) {
        Color.clear
          .aspectRatio(landscape ? 1.77 : 0.68, contentMode: .fit)
          .overlay { Artwork(title: title, kind: landscape ? .background : .poster) }
          .overlay(alignment: .bottomLeading) {
            if landscape {
              ZStack(alignment: .bottomLeading) {
                LinearGradient(
                  colors: [.clear, .black.opacity(0.68)],
                  startPoint: .center, endPoint: .bottom)
                GeometryReader { geo in
                  Capsule().fill(.white.opacity(0.32))
                    .overlay(alignment: .leading) {
                      Capsule().fill(.white).frame(width: geo.size.width * progress)
                    }
                }
                .frame(height: 3).padding(10)
              }
            }
          }
          .overlay(alignment: .topLeading) {
            if model.linked && model.isSaved(title) {
              Image(systemName: "bookmark.fill").font(.caption.bold()).padding(7)
                .background(.black.opacity(0.6), in: Circle()).padding(6).accessibilityHidden(true)
            }
          }
          .overlay(alignment: .topTrailing) {
            if model.downloads.ready(title) {
              Image(systemName: "checkmark.circle.fill").symbolRenderingMode(.palette)
                .foregroundStyle(.black, .mint).font(.title3).padding(6).accessibilityHidden(true)
            }
          }
          .clipShape(.rect(cornerRadius: 12))
          .overlay {
            RoundedRectangle(cornerRadius: 12).strokeBorder(
              .white.opacity(isSelected ? 1 : 0.12),
              lineWidth: isSelected ? 2.5 : 0.6)
          }
        if let rank = title.rank {
          Text("#\(rank) · " + title.name).font(.caption.bold()).lineLimit(2)
        } else if let added = title.added {
          Text("Added " + added).font(.caption)
        } else if title.offers != nil && title.poster == nil {
          Text(title.name).font(.caption.bold()).lineLimit(2)
        }
        if landscape {
          VStack(alignment: .leading, spacing: 2) {
            Text(title.name).font(.subheadline.bold())
            let remaining = model.remaining(title)
            Text([title.episode, "\(remaining)m left"].compactMap { $0 }.joined(separator: " · "))
              .foregroundStyle(.secondary).font(.caption)
          }
        }
      }
      .contentShape(.rect)
    }
    .buttonStyle(.plain)
    .contextMenu {
      if model.linked && model.watchKey(title) != nil {
        Button {
          model.toggle(title)
        } label: {
          Label(
            model.isSaved(title) ? "Remove from Watchlist" : "Add to Watchlist",
            systemImage: "bookmark")
        }
      }
    }
    .accessibilityLabel(title.name)
    .accessibilityValue(
      [
        model.downloads.availability(title), title.episode,
        model.linked && model.isSaved(title) ? "In Watchlist" : nil,
        landscape ? "\(Int(progress * 100)) percent watched" : nil,
      ]
      .compactMap { $0 }.joined(separator: ", ")
    )
    .accessibilityAddTraits(isSelected ? .isSelected : [])
  }
}

extension View {
  fileprivate func presentScreening(active: Bool) -> some View {
    modifier(ScreeningPresentation(active: active))
  }
}

private struct ScreeningPresentation: ViewModifier {
  @Environment(Screening.self) private var model
  let active: Bool

  func body(content: Content) -> some View {
    content
      .sheet(
        isPresented: Binding(
          get: { active && model.showConnection },
          set: { if active { model.showConnection = $0 } })
      ) {
        RouteSheet()
      }
      .sheet(
        isPresented: Binding(
          get: { active && model.showSync },
          set: { if active { model.showSync = $0 } })
      ) { SyncReview() }
      .sheet(
        isPresented: Binding(
          get: { active && model.showImports },
          set: { if active { model.showImports = $0 } })
      ) { ImportSaves() }
      .sheet(
        isPresented: Binding(
          get: {
            active && model.playing == nil && !model.showConnection && model.downloads.panel != nil
          },
          set: { if active && !$0 { model.downloads.panel = nil } })
      ) {
        DownloadSheet()
      }
  }
}
