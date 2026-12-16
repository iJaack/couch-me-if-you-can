import NukeUI
import SwiftUI
import Vision

#if os(macOS)
private typealias PlatformImage = NSImage
#else
private typealias PlatformImage = UIImage
#endif

/// Serialize Vision work off the main actor and remember only the decision.
private actor PosterReader {
  static let shared = PosterReader()
  private let cache = NSCache<NSString, NSNumber>()

  func hasTitle(_ image: CGImage, at url: URL, name: String) throws -> Bool {
    let key = url.absoluteString as NSString
    if let hit = cache.object(forKey: key) { return hit.boolValue }
    try Task.checkCancellation()
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = false
    request.minimumTextHeight = 0.025
    try VNImageRequestHandler(cgImage: image).perform([request])
    let text = (request.results ?? []).compactMap { observation -> PosterLettering? in
      guard let string = observation.topCandidates(1).first?.string else { return nil }
      return PosterLettering(text: string, bounds: observation.boundingBox)
    }
    let result = PosterLettering.containsTitle(name, in: text)
    cache.countLimit = 300
    cache.setObject(NSNumber(value: result), forKey: key)
    return result
  }
}

struct PosterLettering {
  let text: String
  let bounds: CGRect

  static func containsTitle(_ name: String, in lines: [Self]) -> Bool {
    func letters(_ text: String) -> String {
      text.folding(options: [.diacriticInsensitive, .caseInsensitive], locale: .current)
        .filter { $0.isLetter || $0.isNumber }
    }
    let printed = letters(lines.map(\.text).joined())
    let title = letters(name)
    if !title.isEmpty && printed.contains(title) { return true }
    // A stylized title may be recognized as symbols or split across lines.
    return lines.contains { $0.bounds.height >= 0.063 && $0.bounds.width >= 0.30 }
  }
}

struct Artwork: View {
  enum Kind: String { case poster, background, logo, thumbnail }
  let title: Title
  var kind: Kind = .background
  @State private var unlettered: URL?

  private func metaHub(_ kind: Kind) -> URL? {
    guard let imdb = title.imdb,
      imdb.range(of: #"^tt[0-9]{7,10}$"#, options: .regularExpression) != nil
    else { return nil }
    let key = kind == .thumbnail ? "poster" : kind.rawValue
    return URL(string: "https://images.metahub.space/\(key)/medium/\(imdb)/img")
  }

  private var source: URL? {
    if let url = metaHub(kind) { return url }
    if kind != .logo, let poster = title.poster, poster.hasPrefix("https://media.trakt.tv/") {
      return URL(string: poster)
    }
    return nil
  }

  var body: some View {
    GeometryReader { geo in
      let size = geo.size
      LazyImage(url: source) { state in
        if let image = state.imageContainer?.image {
          if kind == .logo {
            displayImage(image).renderingMode(.template).resizable().scaledToFit()
              .foregroundStyle(.white).shadow(color: .black.opacity(0.35), radius: 5, y: 1)
          } else if kind == .poster, let source, image.size.width < image.size.height {
            portrait(image, source: source, size: size)
          } else {
            photo(image, size: size, needsTitle: kind == .poster)
          }
        } else if kind != .logo, let jpeg = title.jpeg, let data = Data(base64Encoded: jpeg),
          let image = PlatformImage(data: data)
        {
          // The companion's inline JPEGs are landscape stills.
          photo(image, size: size, needsTitle: kind == .poster)
        } else {
          ZStack {
            if kind != .logo {
              LinearGradient(
                colors: [Color(red: 0.1, green: 0.24, blue: 0.32), .black],
                startPoint: .topLeading, endPoint: .bottomTrailing)
            }
            if kind == .poster || kind == .logo {
              Text(title.name)
                .font(kind == .logo ? .largeTitle.bold() : .headline)
                .minimumScaleFactor(0.45).lineLimit(kind == .logo ? 2 : 4)
                .multilineTextAlignment(kind == .logo ? .leading : .center)
                .padding(kind == .logo ? 0 : 9)
            }
          }
        }
      }
      .frame(width: size.width, height: size.height, alignment: kind == .logo ? .leading : .center)
      .clipped()
    }
    .accessibilityLabel(title.name)
    .accessibilityHidden(kind != .logo)
  }

  private func portrait(_ image: PlatformImage, source: URL, size: CGSize) -> some View {
    Group {
      if unlettered == source, let alternate = metaHub(.background) {
        // Prefer a clean still if the poster lettering was inconclusive.
        LazyImage(url: alternate) { state in
          photo(state.imageContainer?.image ?? image, size: size, needsTitle: true)
        }
      } else {
        photo(image, size: size, needsTitle: unlettered == source)
      }
    }
    .task(id: source, priority: .utility) {
      #if os(macOS)
      let pixels = image.cgImage(forProposedRect: nil, context: nil, hints: nil)
      #else
      let pixels = image.cgImage
      #endif
      guard let cg = pixels,
        let printed = try? await PosterReader.shared.hasTitle(cg, at: source, name: title.name),
        !Task.isCancelled
      else { return }
      unlettered = printed ? nil : source
    }
  }

  private func displayImage(_ image: PlatformImage) -> Image {
    #if os(macOS)
    Image(nsImage: image)
    #else
    Image(uiImage: image)
    #endif
  }

  private func photo(_ image: PlatformImage, size: CGSize, needsTitle: Bool) -> some View {
    displayImage(image).resizable().scaledToFill()
      .frame(width: size.width, height: size.height).clipped()
      .overlay(alignment: .bottom) {
        if needsTitle {
          let width = size.width
          LinearGradient(
            colors: [.clear, .black.opacity(0.90)], startPoint: .top, endPoint: .bottom
          )
          .frame(height: width * 0.8)
          LazyImage(url: metaHub(.logo)) { state in
            if let logo = state.image {
              logo.renderingMode(.template).resizable().scaledToFit()
            } else {
              Text(title.name)
                .font(.system(size: width * 0.17, weight: .heavy, design: .rounded))
                .multilineTextAlignment(.center).lineLimit(3).minimumScaleFactor(0.45)
            }
          }
          .foregroundStyle(.white)
          .frame(width: width * 0.88, height: width * 0.48, alignment: .bottom)
          .padding(.bottom, width * 0.13).shadow(color: .black.opacity(0.75), radius: 3, y: 1)
        }
      }
  }
}
