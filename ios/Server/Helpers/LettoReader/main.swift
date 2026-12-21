import AppKit
import ApplicationServices
// The blocked profile name comes from the server settings, never from source.
let blockedViewer=(ProcessInfo.processInfo.environment["TVHUB_BLOCKED_VIEWER"] ?? "").lowercased()
typealias Element = AXUIElement
func get(_ el:Element,_ key:String)->CFTypeRef? {
 var value:CFTypeRef?
 guard AXUIElementCopyAttributeValue(el,("AX"+key) as CFString,&value) == .success else {return nil}
 return value
}
func string(_ el:Element,_ key:String)->String {get(el,key) as? String ?? ""}
func walk(_ el:Element,_ depth:Int=0,_ visit:(Element,String)->Bool) {
 if depth>45 || visit(el,string(el,"Role")) {return}
 for child in get(el,"Children") as? [Element] ?? [] {walk(child,depth+1,visit)}
}
guard AXIsProcessTrusted(), let app=NSWorkspace.shared.runningApplications.first(where:{$0.localizedName=="Ardia"}) else {exit(2)}
if CommandLine.arguments.contains("--ready") {exit(0)}
let root=AXUIElementCreateApplication(app.processIdentifier)
guard let wins=get(root,"Windows") as? [Element],wins.count==1 else {exit(3)}
if NSWorkspace.shared.frontmostApplication == app {exit(5)}
var area:Element?
walk(wins[0]) { e,r in
 if r=="AXWebArea" {
  if (get(e,"URL") as? URL)?.absoluteString=="https://www.hbomax.com/" {area=e}
  return true
 }
 return false
}
guard let web=area else {exit(4)}
if CommandLine.arguments.contains("--scroll") {
 guard let parent=get(web,"Parent"),CFGetTypeID(parent)==AXUIElementGetTypeID() else {exit(6)}
 let scroll=parent as! Element
 guard let bar=get(scroll,"VerticalScrollBar"),CFGetTypeID(bar)==AXUIElementGetTypeID() else {exit(7)}
 guard AXUIElementSetAttributeValue(bar as! Element,"AXValue" as CFString,0.085 as NSNumber) == .success else {exit(8)}
 exit(0)
}
var reading=false, done=false, invalid=false
var links=[String]()
walk(web){e,r in
 if done {return true}
 if r=="AXWebArea" && !CFEqual(e,web) {return true}
 let s=["Title","Description","Value"].map{string(e,$0)}.filter{!$0.isEmpty}.first?.replacingOccurrences(of:"[\\u2066-\\u2069]",with:"",options:.regularExpression) ?? ""
 if r=="AXHeading" {
  if reading {done=true;return true}
  reading=s=="Continue Watching"
 }
 if !reading && ((!blockedViewer.isEmpty && s.lowercased().contains(blockedViewer)) || s=="Sign In" || s=="Who's Watching?") {invalid=true}
 if reading && r=="AXLink" && s.hasPrefix("Watch ") {links.append(s)}
 return false
}
guard !invalid else {exit(9)}
print(String(data:try JSONEncoder().encode(links),encoding:.utf8)!)
