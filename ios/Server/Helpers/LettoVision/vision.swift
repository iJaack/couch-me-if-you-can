import AppKit
import ScreenCaptureKit
import Vision

struct Line: Codable {
    let text: String
    let x,y,w,h,confidence: Double
}

func recognize(_ image: CGImage) throws -> [Line] {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["it-IT","en-US"]
    request.usesLanguageCorrection = false
    try VNImageRequestHandler(cgImage:image).perform([request])
    return (request.results ?? []).compactMap { item in
        guard let best = item.topCandidates(1).first, best.confidence >= 0.6 else {return nil}
        let b = item.boundingBox
        return Line(text:best.string,x:b.minX,y:1-b.maxY,w:b.width,h:b.height,confidence:Double(best.confidence))
    }
}
func fixture() -> CGImage {
    let image = NSImage(size:NSSize(width:1300,height:800))
    image.lockFocus()
    NSColor.black.setFill()
    NSRect(x:0,y:0,width:1300,height:800).fill()
    for (x,y,label) in [(720,730,"Viewer"),(80,620,"Continua a guardare"),(80,460,"Demo Series"),(80,410,"S2 E4"),(80,280,"Popular now"),(80,180,"Unrelated")] {
        (label as NSString).draw(at:CGPoint(x:x,y:y),withAttributes:[.font:NSFont.systemFont(ofSize:32,weight:.bold),.foregroundColor:NSColor.white])
    }
    image.unlockFocus()
    return image.cgImage(forProposedRect:nil,context:nil,hints:nil)!
}
let homes = ["netflix":"https://www.netflix.com/browse","disney":"https://www.disneyplus.com/it-it/home","prime":"https://www.primevideo.com","apple":"https://tv.apple.com/it"]
func valid(_ service:String, _ id:String) throws -> Bool {
    guard let home=homes[service], id.hasPrefix("tab-"), NSWorkspace.shared.frontmostApplication?.bundleIdentifier != "com.ardia.browser" else {return false}
    let task=Process(), pipe=Pipe()
    task.executableURL=FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".local/bin/ardia")
    task.arguments=["call","tabs.list","--json"]
    task.standardOutput=pipe
    try task.run()
    let bytes=pipe.fileHandleForReading.readDataToEndOfFile()
    task.waitUntilExit()
    guard task.terminationStatus==0,let tabs=try JSONSerialization.jsonObject(with:bytes) as? [[String:Any]] else {return false}
    let active=tabs.filter{$0["active"] as? Bool == true}
    guard active.count==1,let tab=active.first,let url=tab["url"] as? String else {return false}
    return tab["id"] as? String == id && tab["profile"] as? String == "default" && tab["muted"] as? Bool == true && tab["loading"] as? Bool == false && (url==home || url==home+"/")
}
@main struct LettoVision {
    @MainActor static func main() async throws {
        let args=CommandLine.arguments
        if args.count==2 && args[1]=="--fixture" {
            print(String(decoding:try JSONEncoder().encode(recognize(fixture())),as:UTF8.self))
            return
        }
        guard CGPreflightScreenCaptureAccess() else {exit(2)}
        if args.count==2 && args[1]=="--ready" {return}
        guard args.count==3,try valid(args[1],args[2]) else {exit(3)}
        let content=try await SCShareableContent.excludingDesktopWindows(true,onScreenWindowsOnly:true)
        let windows=content.windows.filter{$0.owningApplication?.bundleIdentifier=="com.ardia.browser" && $0.windowLayer==0 && $0.frame.width>500 && $0.frame.height>360}
        guard windows.count==1,let window=windows.first else {exit(4)}
        let filter=SCContentFilter(desktopIndependentWindow:window)
        let config=SCStreamConfiguration()
        let scale=min(2.0,2400/window.frame.width)
        config.width=Int(window.frame.width*scale)
        config.height=Int(window.frame.height*scale)
        config.showsCursor=false
        config.ignoreShadowsSingleWindow=true
        config.capturesAudio=false
        let shot=try await SCScreenshotManager.captureImage(contentFilter:filter,configuration:config)
        guard try valid(args[1],args[2]) else {exit(3)}
        // Trim the sidebar and toolbar before recognition.
        let crop=CGRect(x:shot.width/8,y:shot.height/14,width:shot.width-shot.width/8,height:shot.height-shot.height/14)
        guard let page=shot.cropping(to:crop) else {exit(5)}
        let result=try recognize(page)
        guard try valid(args[1],args[2]) else {exit(3)}
        print(String(decoding:try JSONEncoder().encode(result),as:UTF8.self))
    }
}
