import AppKit
import ApplicationServices
typealias Element = AXUIElement
// Household profile names come from the server settings, never from source.
let environment=ProcessInfo.processInfo.environment
let viewer=(environment["TVHUB_VIEWER"] ?? "").lowercased()
let blockedViewer=(environment["TVHUB_BLOCKED_VIEWER"] ?? "").lowercased()
func named(_ text:String,_ name:String)->Bool {
 !name.isEmpty && text.range(of:"\\b"+NSRegularExpression.escapedPattern(for:name)+"\\b",options:.regularExpression) != nil
}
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
let homes=[
 "netflix":["www.netflix.com/browse"],
 "disney":["www.disneyplus.com/home","www.disneyplus.com/it-it/home","www.disneyplus.com/it-it"],
 "prime":["www.primevideo.com","www.primevideo.com/region/eu","www.primevideo.com/storefront/home"],
 "apple":["tv.apple.com/it","tv.apple.com/it/home"],
 "now":["www.nowtv.it","www.nowtv.it/home"],
 "rai":["www.raiplay.it"],"mediaset":["mediasetinfinity.mediaset.it"],
 "dazn":["www.dazn.com/it-IT/home"],"stremio":["web.stremio.com"],
 "youtube":["www.youtube.com"],"twitch":["www.twitch.tv"]]
guard CommandLine.arguments.count==2,let allowed=homes[CommandLine.arguments[1]] else {exit(4)}
var area:Element?
walk(wins[0]) { e,r in
 if r=="AXWebArea" {
  if let url=get(e,"URL") as? URL,url.scheme=="https",let host=url.host,
     allowed.contains(host+(url.path=="/" ? "" : url.path)) {area=e}
  return true
 }
 return false
}
guard let web=area else {exit(4)}
var reading=false, done=false, owner=false,blocked=false
var links=[String]()
let headings=["continue watching","keep watching","resume watching","continua a guardare","continua la visione","riprendi a guardare","riprendi la visione","continua a vedere","prosegui la visione","guarda ancora","in visione"]
walk(web){e,r in
 if done || links.count>=12 {return true}
 if r=="AXWebArea" && !CFEqual(e,web) {return true}
 if !["AXHeading","AXButton","AXPopUpButton","AXLink","AXImage","AXStaticText"].contains(r) {return false}
 let s=["Title","Description","Value"].map{string(e,$0)}.filter{!$0.isEmpty}.first?.replacingOccurrences(of:"[\\u2066-\\u2069]",with:"",options:.regularExpression).trimmingCharacters(in:.whitespacesAndNewlines) ?? ""
 let lower=s.lowercased()
 if !reading {
  if ["sign in","accedi","log in","chi guarda?","chi sta guardando?","who's watching?","seleziona un profilo"].contains(lower) {blocked=true}
  if ["AXButton","AXPopUpButton","AXImage","AXLink"].contains(r) && lower.count<85 {
   if named(lower,blockedViewer) {blocked=true}
   if (!viewer.isEmpty && lower==viewer) || (named(lower,viewer) && ["profile","profilo","account","utente"].contains(where:lower.contains)) {owner=true}
  }
 }
 if r=="AXHeading" {
  if reading {done=true;return true}
  reading=headings.contains(lower) || (!viewer.isEmpty && (lower=="continue watching for "+viewer || lower=="continua a guardare per "+viewer))
  if reading && !viewer.isEmpty && lower.hasSuffix(" "+viewer) {owner=true}
 }
 if reading && owner && !blocked && (r=="AXLink" || r=="AXButton") && s.count<=200 && !s.isEmpty {links.append(s)}
 return false
}
let result:[String:Any]=["state":blocked ? "login or picker" : !owner ? "unconfirmed profile" : links.isEmpty ? "no row":"ok","links":links]
print(String(data:try JSONSerialization.data(withJSONObject:result),encoding:.utf8)!)
