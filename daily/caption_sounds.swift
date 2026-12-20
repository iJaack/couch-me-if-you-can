// Local, overlapping sound windows for the Japanese speech coverage check.
import CoreMedia
import Foundation
import SoundAnalysis

final class Listener: NSObject, SNResultsObserving {
    func request(_ request: SNRequest, didProduce result: SNResult) {
        guard let result = result as? SNClassificationResult else { return }
        let span = result.timeRange
        func percent(_ label: String) -> Int {
            Int((result.classification(forIdentifier: label)?.confidence ?? 0) * 100)
        }
        print(span.start.seconds, span.end.seconds, percent("music"), percent("singing"),
              percent("speech"), percent("laughter"))
    }

    func request(_ request: SNRequest, didFailWithError error: Error) { exit(1) }
}

let analyzer = try SNAudioFileAnalyzer(url: URL(fileURLWithPath: CommandLine.arguments[1]))
let request = try SNClassifySoundRequest(classifierIdentifier: .version1)
let listener = Listener()
try analyzer.add(request, withObserver: listener)
analyzer.analyze()
