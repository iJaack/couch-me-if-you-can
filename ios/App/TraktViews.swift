import SwiftUI
import TVHubGlass

struct TraktDetails: View {
  @Environment(Screening.self) private var model
  let title: Title
  let key: String
  @State private var draft: RatingTarget?
  @State private var confirmWatch = false
  @State private var removal: Title?

  private var plays: [Title] { model.plays.filter { $0.id == key } }
  private var isEpisode: Bool { key.hasPrefix("e-") }
  private var target: String { isEpisode ? title.episode ?? "Episode" : title.format }

  var body: some View {
    VStack(alignment: .leading, spacing: 12) {
      let score = title.score ?? plays.first?.score
      let mine = model.personalRating(key)
      if score != nil || mine != nil {
        HStack(spacing: 16) {
          if let score {
            Label(
              "Trakt \(score.formatted(.number.precision(.fractionLength(1))))", systemImage: "star"
            )
          }
          if let mine { Label("You \(mine)/10", systemImage: "star.fill").foregroundStyle(.mint) }
        }.font(.subheadline.weight(.semibold))
      }
      if let point = model.snapshot.activity?.progress[title.id], point.position != nil,
        model.position(title) > 0
      {
        Label(
          "\(model.remaining(title)) min left · \(point.source)",
          systemImage: point.source == "iPhone" ? "iphone" : "tv"
        )
        .font(.subheadline).foregroundStyle(.secondary)
      }
      if let date = plays.first?.watchDate {
        Text("Last watched \(date)").foregroundStyle(.secondary).font(.subheadline)
      }
      ViewThatFits(in: .horizontal) {
        HStack { actions }
        VStack(alignment: .leading) { actions }
      }
      if let status = model.syncStatus {
        Button {
          model.showSync = true
        } label: {
          Label(status, systemImage: "arrow.triangle.2.circlepath")
        }.font(.subheadline)
      }
      if !plays.isEmpty {
        DisclosureGroup("History") {
          ForEach(plays, id: \.historyId) { play in
            HStack {
              Text(play.watchDate ?? "Watched").font(.subheadline)
              Spacer()
              Button(role: .destructive) {
                removal = play
              } label: {
                Image(systemName: "minus.circle").frame(width: 44, height: 44)
              }.accessibilityLabel("Remove play from \(play.watchDate ?? "history")")
            }
          }
        }.tint(.white).padding(.top, 4)
      }
    }
    .sheet(item: $draft) { item in
      RatingEditor(title: title, target: item)
        .presentationDetents([.medium, .large])
    }
    .alert(
      "Mark \(title.name) · \(target) as watched?", isPresented: $confirmWatch
    ) {
      Button("Mark watched") { model.enqueue("watch", key: key, title: title) }
      Button("Cancel", role: .cancel) {}
    } message: {
      Text("Add one play to your Trakt history.")
    }
    .removePlay($removal)
  }

  @ViewBuilder private var actions: some View {
    if isEpisode, let series = model.watchKey(title) {
      Menu {
        Button("Rate episode · \(target)") { draft = RatingTarget(id: key, label: target) }
        Button("Rate series") { draft = RatingTarget(id: series, label: "Series") }
      } label: {
        Label("Rate", systemImage: "star")
      }.buttonStyle(.glass)
    } else {
      Button {
        draft = RatingTarget(id: key, label: target)
      } label: {
        Label(model.personalRating(key) == nil ? "Rate" : "Edit rating", systemImage: "star")
      }.buttonStyle(.glass)
    }
    if key.hasPrefix("m-") || isEpisode {
      Button {
        confirmWatch = true
      } label: {
        Label("Mark watched", systemImage: "checkmark.circle")
      }.buttonStyle(.glass)
    }
  }
}

private struct RatingTarget: Identifiable {
  let id: String
  let label: String
}

private struct RatingEditor: View {
  @Environment(Screening.self) private var model
  @Environment(\.dismiss) private var dismiss
  @Environment(\.dynamicTypeSize) private var size
  let title: Title
  let target: RatingTarget
  @State private var draft: Int?
  var body: some View {
    NavigationStack {
      ScrollView {
        VStack(spacing: 18) {
          Text(title.name).font(.title2.bold()).multilineTextAlignment(.center)
          Text(target.label).foregroundStyle(.secondary)
          LazyVGrid(
            columns: Array(
              repeating: GridItem(.flexible()), count: size.isAccessibilitySize ? 3 : 5),
            spacing: 12
          ) {
            ForEach(1...10, id: \.self) { score in
              Button {
                draft = score
              } label: {
                Text(String(score)).font(.title3.bold()).frame(maxWidth: .infinity, minHeight: 50)
                  .foregroundStyle(draft == score ? .black : .white)
                  .background(draft == score ? Color.white : .white.opacity(0.1), in: Capsule())
              }.buttonStyle(.plain)
                .accessibilityLabel("\(score) out of 10")
                .accessibilityAddTraits(draft == score ? .isSelected : [])
            }
          }
          if model.personalRating(target.id) != nil {
            Button("Clear rating", role: .destructive) {
              model.enqueue("unrate", key: target.id, title: title)
              dismiss()
            }.frame(minHeight: 44)
          }
        }.padding(20)
      }
      .navigationTitle("Your rating")
    #if os(iOS)
      .navigationBarTitleDisplayMode(.inline)
    #endif
      .toolbar {
        ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
        ToolbarItem(placement: .confirmationAction) {
          Button("Save") {
            if let draft { model.enqueue("rate", key: target.id, title: title, rating: draft) }
            dismiss()
          }.disabled(draft == nil)
        }
      }
    }.onAppear { draft = model.personalRating(target.id) }
  }
}

extension View {
  func removePlay(_ play: Binding<Title?>) -> some View {
    modifier(RemovePlay(play: play))
  }
}

private struct RemovePlay: ViewModifier {
  @Environment(Screening.self) private var model
  @Binding var play: Title?
  func body(content: Content) -> some View {
    content.alert(
      "Remove this play?",
      isPresented: Binding(
        get: { play != nil }, set: { if !$0 { play = nil } }),
      presenting: play
    ) { item in
      Button("Remove play", role: .destructive) {
        model.enqueue("remove", key: item.id, title: item, history: item.historyId)
      }
      Button("Cancel", role: .cancel) {}
    } message: { item in
      Text("\(item.name) · \(item.watchDate ?? "")\nOther plays will stay.")
    }
  }
}

struct ActivityLibrary: View {
  @Environment(Screening.self) private var model
  let select: (Title) -> Void
  @State private var removal: Title?

  var body: some View {
    let events = model.libraryTitles
    if events.isEmpty {
      ContentUnavailableView(
        model.librarySection == .history ? "No plays yet" : "No ratings yet",
        systemImage: model.librarySection == .history ? "clock" : "star",
        description: Text(
          model.librarySection == .history
            ? "Finish a movie or an episode to see it here." : "Open a title and choose Rate."))
    } else {
      LazyVStack(alignment: .leading, spacing: 14) {
        ForEach(events, id: \.activityRowID) { event in
          HStack(spacing: 12) {
            Button {
              select(model.playable(event))
            } label: {
              HStack(spacing: 14) {
                Artwork(title: event, kind: .poster).frame(width: 62, height: 90)
                  .clipShape(.rect(cornerRadius: 10))
                VStack(alignment: .leading, spacing: 5) {
                  Text(event.name).font(.headline)
                  Text(
                    [event.episode ?? event.format, event.watchDate].compactMap { $0 }.joined(
                      separator: " · ")
                  )
                  .font(.subheadline).foregroundStyle(.secondary)
                  if let score = model.personalRating(event.id) {
                    Label("\(score)/10", systemImage: "star.fill").font(.subheadline)
                      .foregroundStyle(.mint)
                  }
                }
                Spacer(minLength: 0)
              }.contentShape(.rect)
            }.buttonStyle(.plain)
            if let date = event.watchDate {
              Button {
                removal = event
              } label: {
                Image(systemName: "minus.circle").frame(width: 44, height: 44)
              }.accessibilityLabel("Remove play from \(date)")
            }
          }
        }
      }.padding(.horizontal, 18).removePlay($removal)
    }
  }
}

extension Title {
  var activityRowID: String { historyId ?? id }
}

struct ImportSaves: View {
  @Environment(Screening.self) private var model
  @Environment(\.dismiss) private var dismiss
  @State private var selection = Set<String>()
  var body: some View {
    NavigationStack {
      List {
        Section {
          ForEach(model.privateSaves) { title in
            Button {
              if !selection.insert(title.id).inserted { selection.remove(title.id) }
            } label: {
              Label(
                title.name,
                systemImage: selection.contains(title.id) ? "checkmark.circle.fill" : "circle"
              )
              .frame(minHeight: 44)
            }.disabled(title.activityID == nil)
          }
        } header: {
          Text("Choose which iPhone saves to add to Trakt. Unselected titles stay on this phone.")
        }
        Button("Keep on iPhone") { finish() }
      }
      .navigationTitle("Review saves")
    #if os(iOS)
      .navigationBarTitleDisplayMode(.inline)
    #endif
      .toolbar {
        ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
        ToolbarItem(placement: .confirmationAction) {
          Button("Add \(selection.count)") {
            for title in model.privateSaves where selection.contains(title.id) {
              if let key = model.watchKey(title) {
                model.enqueue("save", key: key, title: title, imported: true)
              }
            }
            finish()
          }.disabled(selection.isEmpty)
        }
      }
    }
  }
  private func finish() {
    model.snapshot.importedAccount = model.account
    model.persist()
    dismiss()
  }
}

struct SyncReview: View {
  @Environment(Screening.self) private var model
  @Environment(\.dismiss) private var dismiss
  private func stamp(_ value: Double?) -> String {
    guard let value else { return "Finished" }
    return Duration.seconds(value).formatted(.time(pattern: .hourMinuteSecond))
  }
  var body: some View {
    NavigationStack {
      List {
        Section {
          Text(model.syncStatus ?? "Up to date")
          if let at = model.snapshot.activity?.updated, at > 0 {
            Text("Last synced \(Date(timeIntervalSince1970: at).formatted())").foregroundStyle(
              .secondary)
          }
          Button("Retry sync") {
            if model.linked {
              model.enqueue("retry", key: "")
            } else {
              Task { await model.refresh() }
            }
          }
        }
        ForEach(model.conflicts) { event in
          Section(event.title?.name ?? "Playback position") {
            let other = model.snapshot.activity?.progress[event.key]
            Button("Keep \(other?.source ?? "Mini") · \(stamp(other?.position))") {
              model.resolve(event, usePhone: false)
            }
            Button("Use iPhone · \(stamp(event.position))") {
              model.resolve(event, usePhone: true)
            }
          }
        }
        if !model.localChanges.isEmpty {
          Section("Waiting for the Mini") {
            ForEach(model.localChanges) { event in
              HStack {
                Text(event.title?.name ?? "Refresh").lineLimit(2)
                Spacer()
                if !model.syncingActivity && !event.isPosition {
                  Button("Undo") {
                    model.snapshot.outbox?.removeAll { $0.id == event.id }
                    model.persist()
                  }
                }
              }
            }
          }
        }
        if let missing = model.snapshot.activity?.unmatched, !missing.isEmpty {
          Section("No exact Trakt match") {
            ForEach(missing, id: \.self) { key in
              Text(model.saved.first(where: { $0.activityID == key })?.name ?? key)
            }
          }
        }
      }.navigationTitle("Trakt")
    #if os(iOS)
      .navigationBarTitleDisplayMode(.inline)
    #endif
        .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
    }
  }
}
