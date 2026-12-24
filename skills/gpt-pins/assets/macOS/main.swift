import AppKit

typealias Object = [String: Any]
enum PinError: Error { case unavailable }

// Only communicate through the installed plugin. Never send the selection on the command line.
func plugin(_ name: String, _ args: Object) throws -> Object {
    guard let codexHome = Bundle.main.object(forInfoDictionaryKey:"GPTPinsCodexHome") as? String,
          codexHome.hasPrefix("/") else { throw PinError.unavailable }
    let script = URL(fileURLWithPath:codexHome)
        .appendingPathComponent("gpt-pins/marketplace/plugins/pinned-messages/server.py").path
    let task = Process()
    task.environment = ProcessInfo.processInfo.environment.merging(["CODEX_HOME":codexHome]) { _,new in new }
    task.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
    task.arguments = ["-I", "-B", script]
    task.currentDirectoryURL = URL(fileURLWithPath: script).deletingLastPathComponent()
    let input = Pipe(), output = Pipe()
    task.standardInput = input
    task.standardOutput = output
    task.standardError = FileHandle.nullDevice
    let request: Object = ["jsonrpc":"2.0", "id":1, "method":"tools/call",
                           "params":["name":name, "arguments":args] as Object]
    var payload = try JSONSerialization.data(withJSONObject: request)
    payload.append(10)
    try task.run()
    defer { if task.isRunning { task.terminate() } }
    try input.fileHandleForWriting.write(contentsOf: payload)
    try input.fileHandleForWriting.close()
    guard let result = try output.fileHandleForReading.readToEnd(),
          let packet = try JSONSerialization.jsonObject(with: result) as? Object,
          let reply = packet["result"] as? Object,
          let meta = reply["_meta"] as? Object,
          let pins = meta["pins"] as? Object else { throw PinError.unavailable }
    return pins
}

func reference(_ row: Object) -> Object {
    row.filter { ["thread","turn","id","revision"].contains($0.key) }
}

final class PinPanel: NSObject, NSWindowDelegate {
    let window = NSPanel(contentRect: NSRect(x:0,y:0,width:470,height:275),
                         styleMask:[.titled,.closable], backing:.buffered, defer:false)
    let heading = NSTextField(labelWithString:"Pin Codex Message")
    let help = NSTextField(wrappingLabelWithString:"")
    let picker = NSPopUpButton(frame:.zero, pullsDown:false)
    let preview = NSTextField(wrappingLabelWithString:"")
    let sent = NSTextField(labelWithString:"")
    let primary = NSButton(title:"Pin Message", target:nil, action:nil)
    let cancel = NSButton(title:"Cancel", target:nil, action:nil)
    let spinner = NSProgressIndicator()
    var rows:[Object] = []
    var saving=false

    override init() {
        super.init()
        window.title = "Pinned Messages"
        window.isReleasedWhenClosed=false
        window.delegate=self
        window.becomesKeyOnlyIfNeeded=false
        let content = window.contentView!
        func place(_ view:NSView,_ x:CGFloat,_ y:CGFloat,_ w:CGFloat,_ h:CGFloat) {
            view.frame=NSRect(x:x,y:y,width:w,height:h)
            content.addSubview(view)
        }
        heading.font = .systemFont(ofSize:17,weight:.semibold)
        place(heading,22,229,395,25)
        help.font = .systemFont(ofSize:13)
        help.textColor = .secondaryLabelColor
        place(help,22,182,426,42)
        picker.target=self
        picker.action=#selector(selectSource)
        place(picker,18,150,434,30)
        preview.font = .systemFont(ofSize:13)
        preview.maximumNumberOfLines=4
        preview.lineBreakMode = .byWordWrapping
        place(preview,22,57,426,67)
        sent.font = .systemFont(ofSize:11)
        sent.textColor = .secondaryLabelColor
        place(sent,22,127,426,17)
        primary.target=self
        primary.action=#selector(save)
        primary.keyEquivalent="\r"
        place(primary,314,14,141,34)
        cancel.target=self
        cancel.action=#selector(close)
        cancel.keyEquivalent="\u{1b}"
        place(cancel,208,14,98,34)
        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.isDisplayedWhenStopped=false
        place(spinner,427,233,16,16)
        picker.isHidden=true
        primary.isHidden=true
    }

    func start(_ selection:String) {
        window.center()
        NSApp.activate(ignoringOtherApps:true)
        window.makeKeyAndOrderFront(nil)
        guard (6...8192).contains(selection.unicodeScalars.count) else {
            message("Choose a phrase", "Select between 6 and 8,192 characters in a saved Codex message.")
            return
        }
        heading.stringValue="Finding the original message…"
        help.stringValue="Searching your local Codex chats."
        preview.stringValue=selection
        spinner.startAnimation(nil)
        DispatchQueue.global(qos:.userInitiated).async {
            let response=try? plugin("pins_match",["selection":selection])
            DispatchQueue.main.async { self.showMatches(response) }
        }
    }

    func showMatches(_ response:Object?) {
        spinner.stopAnimation(nil)
        guard let response, response["status"] as? String == "ok",
              let choices=response["messages"] as? [Object] else {
            message("Couldn’t find the message", "Try a distinctive phrase or open Pinned Messages in ChatGPT and choose the chat.")
            return
        }
        rows=choices
        guard !rows.isEmpty else {
            message("No matching message", "Select a shorter phrase without formatting. For archived chats, use Pinned Messages in the sidebar.")
            return
        }
        heading.stringValue="Pin the full message?"
        help.stringValue = rows.count>1 || response["partial"] as? Bool == true
          ? "Check the source below. The same words can appear in several messages."
          : "Check the source. A copy of this message will be saved on this Mac."
        picker.removeAllItems()
        for (index,row) in rows.enumerated() {
            let project=row["project"] as? String ?? ""
            let title=row["title"] as? String ?? "Untitled chat"
            let sender=row["sender"] as? String ?? ""
            let date=(row["time"] as? NSNumber).map { DateFormatter.localizedString(from:Date(timeIntervalSince1970:$0.doubleValue/1000), dateStyle:.short,timeStyle:.short) } ?? ""
            let label=[sender,title,project].filter{!$0.isEmpty}.joined(separator:" · ")
            picker.addItem(withTitle:"\(index+1). \(label)")
            picker.lastItem?.toolTip=label+" · "+date
        }
        picker.selectItem(at:0)
        picker.isHidden=false
        primary.isHidden=false
        selectSource()
    }

    @objc func selectSource() {
        let row=rows[picker.indexOfSelectedItem]
        sent.stringValue=(row["time"] as? NSNumber).map {DateFormatter.localizedString(from:Date(timeIntervalSince1970:$0.doubleValue/1000),dateStyle:.medium,timeStyle:.medium)} ?? ""
        preview.stringValue=(row["excerpt"] as? String ?? row["text"] as? String ?? "").trimmingCharacters(in:.whitespacesAndNewlines)
        let pinned=row["pinned"] is NSNumber
        primary.title=pinned ? "Already pinned" : "Pin Message"
        primary.isEnabled = !pinned
        picker.toolTip=picker.selectedItem?.toolTip
    }

    @objc func save() {
        guard !saving,primary.isEnabled,rows.indices.contains(picker.indexOfSelectedItem) else {return}
        let key=reference(rows[picker.indexOfSelectedItem])
        saving=true
        picker.isEnabled=false
        primary.isEnabled=false
        cancel.isEnabled=false
        heading.stringValue="Pinning message…"
        spinner.startAnimation(nil)
        DispatchQueue.global(qos:.userInitiated).async {
            let response=try? plugin("pins_save",key)
            DispatchQueue.main.async {
                self.saving=false
                self.cancel.isEnabled=true
                if response?["pinned"] is NSNumber {
                    self.message("Message pinned", "Your Pinned Messages library will update automatically.")
                    DispatchQueue.main.asyncAfter(deadline:.now()+1.4) {self.close()}
                } else {
                    self.message("Couldn’t confirm the pin", "Refresh Pinned Messages to check the result before trying again.")
                }
            }
        }
    }

    func message(_ title:String,_ detail:String) {
        spinner.stopAnimation(nil)
        heading.stringValue=title
        help.stringValue=detail
        preview.stringValue=""
        sent.stringValue=""
        primary.isHidden=true
        picker.isHidden=true
        cancel.title="Close"
        cancel.keyEquivalent="\r"
    }
    func windowShouldClose(_ sender:NSWindow)->Bool { !saving }
    func windowWillClose(_ notification:Notification) { NSApp.terminate(nil) }
    @objc func close() { if !saving {window.close()} }
}

final class Provider:NSObject, NSApplicationDelegate {
    var panel:PinPanel?
    func applicationDidFinishLaunching(_ notification:Notification) {
        NSApp.servicesProvider=self
        DispatchQueue.main.asyncAfter(deadline:.now()+30) { if self.panel==nil {NSApp.terminate(nil)} }
    }
    @objc(pinCodexMessage:userData:error:)
    func receive(_ board:NSPasteboard,userData:String?,error:AutoreleasingUnsafeMutablePointer<NSString?>) {
        guard let text=board.string(forType:.string)?.trimmingCharacters(in:.whitespacesAndNewlines), !text.isEmpty else {
            error.pointee="Select text in a Codex message first."
            return
        }
        DispatchQueue.main.async {
            if let panel=self.panel {panel.window.makeKeyAndOrderFront(nil);return}
            let panel=PinPanel()
            self.panel=panel
            panel.start(text)
        }
    }
}

if CommandLine.arguments.dropFirst() == ["--check"] {
    guard let result = try? plugin("pins_version", ["verify": true]),
          let status = result["status"] as? String, ["ok", "account"].contains(status)
          else { exit(1) }
    print(status)
    exit(0)
}
if CommandLine.arguments.dropFirst() == ["--register"] {
    NSUpdateDynamicServices()
    exit(0)
}
let app=NSApplication.shared
let provider=Provider()
app.delegate=provider
app.run()
