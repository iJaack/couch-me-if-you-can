import SwiftUI
import TVHubGlass

struct PairView: View {
  @Environment(Screening.self) private var model
  @Environment(\.openURL) private var openURL
  @Environment(\.scenePhase) private var phase
  private enum Step: Equatable {
    case start, manual
    case confirm(PairInvite)
    case failure(HubError, PairInvite?)
  }
  private enum Field { case server, code }
  @State private var step: Step = .start
  @State private var address = ""
  @State private var code = ""
  @State private var scanning = false
  @State private var requesting = false
  @State private var validation: String?
  #if DEBUG && targetEnvironment(simulator)
    @State private var simulateDNSFailure =
      ProcessInfo.processInfo.environment["TVHUB_DNS_ONCE"] == "1"
  #endif
  @FocusState private var focus: Field?
  @AccessibilityFocusState private var headingFocused: Bool

  var body: some View {
    GeometryReader { geo in
      let panels = Panels(geo)
      ScrollView {
        if panels.wide {
          HStack(spacing: panels.gutter) {
            intro.frame(width: panels.leadingWidth)
            controls.frame(maxWidth: .infinity)
          }.padding(.vertical, 24).frame(minHeight: geo.size.height)
        } else {
          let gap = panels.horizontal
          let canvas: CGFloat = geo.size.width > 500 ? 550 : 534
          VStack(alignment: .leading, spacing: gap?.height ?? 26) {
            intro.frame(minHeight: gap?.minY, alignment: .center)
            if let gap {
              controls.frame(minHeight: max(0, geo.size.height - gap.maxY))
            } else {
              Spacer(minLength: 0)
              controls
            }
          }
          .padding(.vertical, gap == nil ? 24 : 0)
          .frame(maxWidth: 452, minHeight: gap == nil ? min(geo.size.height, canvas) : nil)
          .fixedSize(horizontal: false, vertical: true)
          .padding(
            .top,
            gap == nil && step != .manual
              ? min(geo.safeAreaInsets.bottom, max(0, geo.size.height - canvas)) : 0
          )
          .frame(maxWidth: .infinity, minHeight: geo.size.height)
        }
      }
      .scrollBounceBehavior(.basedOnSize)
      #if os(iOS)
      .scrollDismissesKeyboard(.interactively)
      #endif
      .background {
        ZStack {
          Color.black
          RadialGradient(
            colors: [Color(red: 0.05, green: 0.34, blue: 0.32), .clear],
            center: .topLeading, startRadius: 0, endRadius: geo.size.width > 500 ? 720 : 560)
          RadialGradient(
            colors: [.indigo.opacity(0.35), .clear], center: .bottomTrailing, startRadius: 0,
            endRadius: geo.size.width > 500 ? 560 : 400)
        }.ignoresSafeArea()
      }
    }
    #if os(iOS)
    .sheet(isPresented: $scanning) {
      NavigationStack {
        PairScanner { result in
          guard scanning else { return }
          scanning = false
          scanned(result)
        }
        .navigationTitle("Scan Mac QR")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
          ToolbarItem(placement: .cancellationAction) {
            Button("Cancel") { scanning = false }
          }
        }
      }
    }
    .onChange(of: phase) { _, value in
      if value == .background { scanning = false }
    }
    #endif
    .onChange(of: step) { _, _ in
      headingFocused = true
    }
  }

  private var setupNote: String {
    #if os(macOS)
    "Turn on Tailscale, then connect to your Mini or open this Mac’s host settings."
    #else
    "Turn on Tailscale, then scan the QR code on your Mac to connect your library."
    #endif
  }

  private var manualNote: String {
    #if os(macOS)
    "With Tailscale connected, enter the address and pairing code shown on the Mini."
    #else
    "Turn on Tailscale. On your Mac mini, open Connection › Devices › Pair Device for the address and code."
    #endif
  }

  private var heading: (symbol: String, title: String, note: String) {
    switch step {
    case .start:
      (
        "play.tv.fill", "TV Hub",
        model.notice ?? setupNote
      )
    case .manual:
      (
        "play.tv.fill", "TV Hub",
        manualNote
      )
    case .confirm:
      (
        "macmini.fill", "Pair with this Mini?",
        "Check that this is your Mac mini before connecting TV Hub."
      )
    case .failure(let issue, _):
      (
        issue == .cameraDenied || issue == .cameraUnavailable
          ? "camera.fill"
          : issue == .qr || issue == .pairing ? "qrcode.viewfinder" : "wifi.exclamationmark",
        issue.title, issue.localizedDescription
      )
    }
  }

  private var intro: some View {
    VStack(alignment: .leading, spacing: 12) {
      Image(systemName: heading.symbol).font(.system(size: 48, weight: .medium))
        .foregroundStyle(
          heading.symbol == "play.tv.fill" || heading.symbol == "macmini.fill"
            ? Color.mint : .orange
        )
        .accessibilityHidden(true)
      Text(heading.title).font(.system(.largeTitle, design: .rounded, weight: .bold))
        .accessibilityAddTraits(.isHeader).accessibilityFocused($headingFocused)
      Text(heading.note).lineSpacing(2).foregroundStyle(.white.opacity(0.78))
      if case .confirm(let invite) = step {
        HStack(spacing: 13) {
          Image(systemName: "lock.fill").foregroundStyle(.mint).accessibilityHidden(true)
          VStack(alignment: .leading, spacing: 4) {
            Text("Mac mini").font(.headline)
            Text(verbatim: invite.displayAddress).font(.subheadline).foregroundStyle(
              .white.opacity(0.86))
          }
          Spacer(minLength: 0)
        }.padding(17).glassEffect(.regular, in: .rect(cornerRadius: 20)).padding(.top, 10)
      }
    }
    .fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading)
    .padding(.horizontal, 28)
  }

  private var controls: some View {
    VStack(alignment: .leading, spacing: 12) {
      switch step {
      case .start:
        #if os(macOS)
        primary("Connect to a Mini", symbol: "network", action: manual)
        if MacHost.detected { SettingsLink { Label("Host on this Mac", systemImage: "macmini") } }
        #else
        primary("Scan Mac QR", symbol: "qrcode.viewfinder", action: scan)
        secondary("Enter manually", action: manual)
        #endif
      case .manual:
        fields
        primary("Pair this device", action: submit)
          .disabled(address.isEmpty || code.isEmpty)
        secondary("Cancel", action: cancel)
      case .confirm(let invite):
        primary("Pair this device") { pair(invite) }
        secondary("Cancel", action: cancel)
      case .failure(let issue, let invite):
        if let invite, issue.retryable {
          primary("Try again", symbol: "arrow.clockwise") { pair(invite) }
        }
        #if os(iOS)
        if issue == .cameraDenied {
          primary("Open Settings") {
            cancel()
            if let settings = URL(string: UIApplication.openSettingsURLString) { openURL(settings) }
          }
        } else if invite == nil || !issue.retryable {
          primary("Scan Mac QR", symbol: "qrcode.viewfinder", action: scan)
        }
        #endif
        secondary("Enter manually", action: manual)
        #if os(iOS)
        if issue == .cameraDenied || (invite != nil && issue.retryable) {
          secondary("Cancel", action: cancel)
        }
        #endif
      }
    }
    .disabled(model.busy || requesting)
    .padding(.horizontal, 28)
  }

  private func primary(_ title: String, symbol: String? = nil, action: @escaping () -> Void)
    -> some View
  {
    Button(action: action) {
      HStack {
        if model.busy || requesting {
          ProgressView().tint(.black)
        } else if let symbol {
          Image(systemName: symbol).accessibilityHidden(true)
        }
        Text(model.busy ? "Connecting…" : title).font(.headline)
      }.frame(maxWidth: .infinity, minHeight: 26).foregroundStyle(.black)
    }
    .buttonStyle(.glassProminent).controlSize(.large).tint(.mint)
  }

  private func secondary(_ title: String, action: @escaping () -> Void) -> some View {
    Button(action: action) {
      Text(title).font(.headline).frame(maxWidth: .infinity, minHeight: 26)
    }
    .buttonStyle(.glass).controlSize(.large)
  }

  private var fields: some View {
    Group {
      Text("Mini address").font(.subheadline.bold()).accessibilityHidden(true)
      TextField("https://mini.example.ts.net:10443", text: $address)
        .accessibilityLabel("Mini address")
        #if os(iOS)
        .textInputAutocapitalization(.never).keyboardType(.URL)
        #endif
        .focused($focus, equals: .server)
        #if os(iOS)
        .submitLabel(.next)
        #endif
        .onSubmit { focus = .code }
        .padding(16).glassEffect(.regular, in: .rect(cornerRadius: 20))
      Text("Pairing code").font(.subheadline.bold()).accessibilityHidden(true)
      TextField("12 characters", text: $code)
        .accessibilityLabel("Pairing code")
        .accessibilityHint("Enter the 12 characters shown on your Mac.")
        .privacySensitive()
        #if os(iOS)
        .keyboardType(.asciiCapable)
        .textInputAutocapitalization(.characters).textContentType(.oneTimeCode)
        #endif
        .focused($focus, equals: .code)
        #if os(iOS)
        .submitLabel(.go)
        #endif
        .onSubmit { submit() }
        .padding(16).glassEffect(.regular, in: .rect(cornerRadius: 20))
      if let validation {
        Text(validation).font(.footnote).foregroundStyle(.orange).fixedSize(
          horizontal: false, vertical: true)
      }
    }.autocorrectionDisabled()
  }

  private func cancel() {
    focus = nil
    address = ""
    code = ""
    validation = nil
    step = .start
  }

  private func manual() {
    code = ""
    validation = nil
    step = .manual
  }

  private func scanned(_ result: Result<PairInvite, HubError>) {
    switch result {
    case .success(let invite):
      address = invite.origin.absoluteString
      step = .confirm(invite)
    case .failure(let issue):
      step = .failure(issue, nil)
    }
  }

  #if os(iOS)
  private func scan() {
    guard !requesting, !scanning else { return }
    #if DEBUG && targetEnvironment(simulator)
      if let fixture = ProcessInfo.processInfo.environment["TVHUB_SCAN_FIXTURE"] {
        if fixture == "denied" { return scanned(.failure(.cameraDenied)) }
        if let invite = try? PairInvite(qr: fixture) { return scanned(.success(invite)) }
        return scanned(.failure(.qr))
      }
    #endif
    requesting = true
    Task {
      defer { requesting = false }
      do {
        try await ScanAccess.request()
        if phase != .background { scanning = true }
      } catch {
        scanned(.failure(error as? HubError ?? .cameraUnavailable))
      }
    }
  }

  #endif

  private func submit() {
    focus = nil
    do {
      let invite = try PairInvite(address: address, code: code)
      code = ""
      pair(invite)
    } catch { validation = error.localizedDescription }
  }

  private func pair(_ invite: PairInvite) {
    guard !model.busy else { return }
    #if DEBUG && targetEnvironment(simulator)
      if simulateDNSFailure && invite.origin.host == "127.0.0.1" {
        simulateDNSFailure = false
        step = .failure(HubError.connection(URLError(.cannotFindHost)), invite)
        return
      }
    #endif
    validation = nil
    Task {
      if let issue = await model.pair(invite) {
        step = .failure(issue, issue.retryable ? invite : nil)
      }
    }
  }
}

struct RouteSheet: View {
  @Environment(Screening.self) private var model
  @Environment(\.dismiss) private var dismiss
  @State private var confirming = false
  @State private var showLegacy = false
  #if os(macOS)
  @Environment(\.openWindow) private var openWindow
  var settings = false
  #endif
  var body: some View {
    NavigationStack {
      Group {
        #if os(macOS)
        if settings || model.client == nil || showLegacy {
          connectionContents
        } else {
          MiniConsoleView(onFallbackConnection: { showLegacy = true })
        }
        #else
        if model.client != nil && !showLegacy {
          MiniConsoleView(onFallbackConnection: { showLegacy = true })
        } else {
          connectionContents
        }
        #endif
      }
      .navigationTitle(model.client != nil && !showLegacy ? "Mini" : "Connection")
      .toolbar {
        ToolbarItem(placement: .confirmationAction) {
          #if os(macOS)
          if !settings { Button("Done") { dismiss() } }
          #else
          Button("Done") { dismiss() }
          #endif
        }
      }
      .confirmationDialog(
        "Disconnect and delete downloads, saves and progress from \(device)?",
        isPresented: $confirming,
        titleVisibility: .visible
      ) {
        Button("Disconnect", role: .destructive) { Task { await model.disconnect() } }
        Button("Cancel", role: .cancel) {}
      }
    }
    #if os(macOS)
    .frame(minWidth: 480, minHeight: 540)
    #else
    .presentationDetents([.large])
    .presentationDragIndicator(.visible)
    #endif
  }

  @ViewBuilder private var connectionContents: some View {
    #if os(macOS)
    Form {
      if MacHost.detected { MacHostSections() }
      if model.client != nil {
        clientSections
      } else if !MacHost.detected {
        Section("Mac mini") {
          Label("No Mini paired", systemImage: "macmini")
          Button("Connect to a Mini") {
            openWindow(id: "main")
            if !settings { dismiss() }
          }
        }
      }
    }
    .formStyle(.grouped)
    #else
    List { clientSections }
    #endif
  }

  private var device: String {
    #if os(macOS)
    "this Mac"
    #else
    "this iPhone"
    #endif
  }

  @ViewBuilder private var clientSections: some View {
    #if os(iOS)
    Section {
      NavigationLink(destination: YouTubeSettings()) {
        Label("YouTube", systemImage: "play.rectangle.fill")
      }
    }
    #endif
    Section {
      Label(
        model.route == .disconnected ? "Mini unavailable" : "Connected to the Mini",
        systemImage: model.route == .disconnected ? "wifi.slash" : "lock.shield.fill"
      )
      .foregroundStyle(model.route == .disconnected ? .orange : .mint)
      #if os(macOS)
      LabeledContent("Server", value: "Mac mini")
      if let notice = model.notice { Text(notice) }
      #else
      Text(
        model.notice
          ?? "At home, allow Local Network access. Away, use Tailscale where permitted. Cellular streaming uses mobile data."
      )
      #endif
      if let updated = model.snapshot.updated {
        LabeledContent("Library updated") { Text(updated, style: .relative) }
      }
      if model.connectionError == .expired {
        Button("Pair again") {
          model.showConnection = false
          model.playing = nil
          model.repairing = true
          #if os(macOS)
          openWindow(id: "main")
          #endif
        }
      }
      Button("Check connection") {
        Task {
          await model.refresh()
          #if os(macOS)
          if !settings && model.route != .disconnected { dismiss() }
          #else
          if model.route != .disconnected { dismiss() }
          #endif
        }
      }.disabled(model.busy)
    }
    Section {
      Button("Disconnect this device", role: .destructive) { confirming = true }
        .disabled(model.busy)
    } footer: {
      Text(
        "Disconnecting deletes downloads, saved titles and progress on \(device). Your Trakt watchlist stays on the Mini."
      )
      #if os(macOS)
      .fixedSize(horizontal: false, vertical: true)
      #endif
    }
  }
}
