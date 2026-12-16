import AVFoundation
import SwiftUI
import VisionKit

@MainActor
enum ScanAccess {
  static func request() async throws {
    guard DataScannerViewController.isSupported else { throw HubError.cameraUnavailable }
    guard await AVCaptureDevice.requestAccess(for: .video) else { throw HubError.cameraDenied }
    guard DataScannerViewController.isAvailable else { throw HubError.cameraUnavailable }
  }
}

struct PairScanner: UIViewControllerRepresentable {
  let finish: (Result<PairInvite, HubError>) -> Void

  func makeCoordinator() -> Coordinator { Coordinator(finish) }

  func makeUIViewController(context: Context) -> DataScannerViewController {
    let scanner = DataScannerViewController(
      recognizedDataTypes: [.barcode(symbologies: [.qr])],
      qualityLevel: .balanced, recognizesMultipleItems: false,
      isGuidanceEnabled: true, isHighlightingEnabled: true)
    scanner.delegate = context.coordinator
    Task { @MainActor [weak scanner] in
      guard let scanner, let receiver = scanner.delegate as? Coordinator else { return }
      do { try scanner.startScanning() } catch {
        receiver.complete(scanner, .failure(.cameraUnavailable))
      }
    }
    return scanner
  }

  func updateUIViewController(_ controller: DataScannerViewController, context: Context) {}

  static func dismantleUIViewController(
    _ scanner: DataScannerViewController, coordinator: Coordinator
  ) {
    coordinator.handler = nil
    scanner.delegate = nil
    scanner.stopScanning()
  }

  @MainActor
  final class Coordinator: NSObject, DataScannerViewControllerDelegate {
    var handler: ((Result<PairInvite, HubError>) -> Void)?
    init(_ handler: @escaping (Result<PairInvite, HubError>) -> Void) { self.handler = handler }

    func complete(_ scanner: DataScannerViewController, _ result: Result<PairInvite, HubError>) {
      guard let handler else { return }
      self.handler = nil
      scanner.stopScanning()
      handler(result)
    }

    func dataScanner(
      _ scanner: DataScannerViewController, didAdd items: [RecognizedItem],
      allItems: [RecognizedItem]
    ) {
      for case .barcode(let barcode) in items {
        guard let payload = barcode.payloadStringValue, let invite = try? PairInvite(qr: payload)
        else {
          return complete(scanner, .failure(.qr))
        }
        return complete(scanner, .success(invite))
      }
    }

    func dataScanner(
      _ scanner: DataScannerViewController,
      becameUnavailableWithError error: DataScannerViewController.ScanningUnavailable
    ) {
      complete(scanner, .failure(.cameraUnavailable))
    }
  }
}
