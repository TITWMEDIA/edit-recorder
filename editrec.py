#!/usr/bin/env python3
"""Edit Recorder: a menu-bar button that records how you edit, locally, only when you start it.

While recording AND Final Cut Pro or DaVinci Resolve is the front app, it logs (events.jsonl):
  - edit actions by name, from the app's Undo menu ("Undo Add Effect")            [Final Cut]
  - shortcuts (keys with Cmd/Ctrl/Opt) and single keys pressed OUTSIDE text fields [never typed text]
  - clicks, with the name of the button/control under the pointer (never field values)
  - a screenshot of the editing window every few seconds and after each action
  - optional voice narration from the microphone (Voice item in the menu)
Outside the editing apps it pauses (menu bar shows PAUSED). Nothing leaves this Mac.
When you stop, sop.py turns the session into a draft SOP and candidate automation rules.

Run:  editrec.py            menu-bar app (normally started by its LaunchAgent)
      editrec.py toggle     start/stop from a hotkey (Keyboard Maestro)
"""
import ctypes, json, os, subprocess, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
CMD = os.path.join(HERE, "CMD")
STATE = os.path.join(HERE, "STATE")
ROOT = os.path.expanduser(os.environ.get("EDITREC_DIR", "~/EditRecorder/sessions"))
EDIT_APPS = {"com.apple.FinalCut": "Final Cut Pro", "com.blackmagic-design.DaVinciResolve": "DaVinci Resolve",
             "com.blackmagic-design.DaVinciResolveLite": "DaVinci Resolve"}
SHOT_EVERY = 3.0          # seconds between screenshots while active
TEXT_ROLES = {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField", "AXSecureTextField"}
NAMED_KEYS = {36: "Return", 48: "Tab", 49: "Space", 51: "Delete", 53: "Esc", 117: "Fwd Delete", 123: "Left", 124: "Right",
              125: "Down", 126: "Up", 115: "Home", 119: "End", 116: "Page Up", 121: "Page Down",
              122: "F1", 120: "F2", 99: "F3", 118: "F4", 96: "F5", 97: "F6", 98: "F7", 100: "F8", 101: "F9", 109: "F10", 103: "F11", 111: "F12"}

if len(sys.argv) > 1 and sys.argv[1] in ("toggle", "start", "stop"):
    open(CMD, "w").write(sys.argv[1]); print("sent", sys.argv[1]); sys.exit(0)

import AppKit, Quartz, objc
import ApplicationServices as AX
from Foundation import NSObject, NSTimer

_carbon = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")
_carbon.IsSecureEventInputEnabled.restype = ctypes.c_bool
def secure_input(): return bool(_carbon.IsSecureEventInputEnabled())

def ax(e, name):
    err, v = AX.AXUIElementCopyAttributeValue(e, name, None)
    return v if err == 0 else None

SYSWIDE = AX.AXUIElementCreateSystemWide()

def focused_role():
    el = ax(SYSWIDE, "AXFocusedUIElement")
    return ax(el, "AXRole") if el is not None else None

def element_at(x, y):
    err, el = AX.AXUIElementCopyElementAtPosition(SYSWIDE, x, y, None)
    if err != 0 or el is None: return {}
    out = {"role": ax(el, "AXRole")}
    for k in ("AXTitle", "AXDescription", "AXHelp", "AXIdentifier"):
        v = ax(el, k)
        if v: out[k[2:].lower()] = str(v)[:120]
    return out   # never AXValue: field contents are not recorded


class Rec:
    def __init__(self):
        self.on = False; self.active = False; self.dir = None; self.t0 = 0
        self.voice = False; self.voice_proc = None; self.vseg = 0
        self.last_shot = 0; self.want_shot = False; self.undo = None; self.app = None; self.pid = None
        self.lock = threading.Lock(); self.n = 0

    def log(self, kind, **kw):
        if not self.dir: return
        kw.update(t=round(time.time() - self.t0, 2), kind=kind)
        with self.lock:
            with open(os.path.join(self.dir, "events.jsonl"), "a") as f: f.write(json.dumps(kw) + "\n")
        self.n += 1

    def start(self):
        self.dir = os.path.join(ROOT, time.strftime("%Y-%m-%d_%H%M%S")); os.makedirs(os.path.join(self.dir, "shots"))
        self.t0 = time.time(); self.on = True; self.active = False; self.undo = None; self.n = 0
        self.log("start", wall=time.strftime("%Y-%m-%d %H:%M:%S"), voice=self.voice)
        open(STATE, "w").write(self.dir); notify("Edit Recorder", "Recording. Click REC in the menu bar to stop.")

    def stop(self):
        if not self.on: return
        self.set_active(False); self.log("stop"); self.on = False
        d = self.dir; self.dir = None
        try: os.remove(STATE)
        except OSError: pass
        notify("Edit Recorder", "Stopped. Writing the draft SOP…")
        subprocess.Popen([sys.executable, os.path.join(HERE, "sop.py"), d], stdout=open(os.path.join(d, "sop.log"), "w"), stderr=subprocess.STDOUT)

    def set_active(self, yes, app=None):
        if yes == self.active: return
        self.active = yes
        self.log("resume" if yes else "pause", app=app)
        if self.voice:
            if yes: self.voice_start()
            else: self.voice_stop()

    def voice_start(self):
        self.vseg += 1; f = os.path.join(self.dir, "voice_%03d.m4a" % self.vseg)
        self.voice_proc = subprocess.Popen(["/opt/homebrew/bin/ffmpeg", "-nostdin", "-loglevel", "error", "-f", "avfoundation", "-i", ":0",
                                            "-ac", "1", "-c:a", "aac", "-b:a", "64k", f], stdin=subprocess.DEVNULL)
        self.log("voice_on", file=os.path.basename(f))

    def voice_stop(self):
        if self.voice_proc:
            self.voice_proc.terminate()
            try: self.voice_proc.wait(5)
            except Exception: self.voice_proc.kill()
            self.voice_proc = None; self.log("voice_off")

    # ---- polling (every 0.5 s on the main thread)
    def tick(self):
        if not self.on: return
        front = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        bid = front.bundleIdentifier() if front else None
        if bid in EDIT_APPS:
            self.app, self.pid = EDIT_APPS[bid], front.processIdentifier()
            self.set_active(True, self.app)
        else:
            self.set_active(False, bid); return
        if self.app == "Final Cut Pro": self.read_undo()
        now = time.time()
        if now - self.last_shot >= SHOT_EVERY or (self.want_shot and now - self.last_shot >= 0.8):
            self.shot(); self.want_shot = False

    def read_undo(self):
        try:
            mb = ax(AX.AXUIElementCreateApplication(self.pid), "AXMenuBar")
            edit = [c for c in (ax(mb, "AXChildren") or []) if ax(c, "AXTitle") == "Edit"][0]
            title = ax(ax(ax(edit, "AXChildren")[0], "AXChildren")[0], "AXTitle")
        except Exception:
            return
        if title != self.undo:
            if self.undo is not None and title and title.startswith("Undo "):
                self.log("action", name=title[5:], app=self.app); self.want_shot = True
            self.undo = title

    def shot(self):
        self.last_shot = time.time()
        wid = front_window(self.pid)
        if not wid: return
        f = os.path.join(self.dir, "shots", "%07.1f.jpg" % (time.time() - self.t0))
        def run():
            subprocess.run(["/usr/sbin/screencapture", "-x", "-o", "-t", "jpg", "-l", str(wid), f])
            if os.path.exists(f): subprocess.run(["/usr/bin/sips", "-Z", "1600", f], capture_output=True)
        threading.Thread(target=run, daemon=True).start()

    # ---- input events (listen-only tap: it sees input, it never changes it)
    def on_event(self, typ, ev):
        if not (self.on and self.active): return
        if typ == Quartz.kCGEventKeyDown:
            if secure_input(): return                     # password fields: nothing at all
            flags = Quartz.CGEventGetFlags(ev); code = Quartz.CGEventGetIntegerValueField(ev, Quartz.kCGKeyboardEventKeycode)
            mods = "".join(s for m, s in ((Quartz.kCGEventFlagMaskControl, "⌃"), (Quartz.kCGEventFlagMaskAlternate, "⌥"),
                                          (Quartz.kCGEventFlagMaskShift, "⇧"), (Quartz.kCGEventFlagMaskCommand, "⌘")) if flags & m)
            strong = any(flags & m for m in (Quartz.kCGEventFlagMaskControl, Quartz.kCGEventFlagMaskAlternate, Quartz.kCGEventFlagMaskCommand))
            role = focused_role()
            if role in TEXT_ROLES and not strong: return   # typing in a field: never logged
            if role == "AXSecureTextField": return
            name = NAMED_KEYS.get(code)
            if not name:
                _, s = Quartz.CGEventKeyboardGetUnicodeString(ev, 4, None, None)
                ign = Quartz.CGEventCreateCopy(ev); Quartz.CGEventSetFlags(ign, 0)
                _, s = Quartz.CGEventKeyboardGetUnicodeString(ign, 4, None, None)
                name = (s or "?").upper()
            self.log("key", keys=mods + name, app=self.app); self.want_shot = True
        elif typ in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventRightMouseDown):
            p = Quartz.CGEventGetLocation(ev)
            el = element_at(p.x, p.y)
            if el.get("role") == "AXSecureTextField": el = {"role": "AXSecureTextField"}
            self.log("click", button="right" if typ == Quartz.kCGEventRightMouseDown else "left",
                     x=int(p.x), y=int(p.y), clicks=Quartz.CGEventGetIntegerValueField(ev, Quartz.kCGMouseEventClickState),
                     on=el, app=self.app)
            self.want_shot = True


def front_window(pid):
    best = None
    for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID) or []:
        if w.get("kCGWindowOwnerPID") != pid or w.get("kCGWindowLayer") != 0: continue
        b = w.get("kCGWindowBounds", {}); area = b.get("Width", 0) * b.get("Height", 0)
        if area > 200 * 200 and (best is None or area > best[0]): best = (area, w["kCGWindowNumber"])
    return best[1] if best else None


def notify(title, text):
    subprocess.Popen(["/usr/bin/osascript", "-e", 'display notification %s with title %s' % (json.dumps(text), json.dumps(title))])


R = Rec()


class App(NSObject):
    def applicationDidFinishLaunching_(self, _):
        self.item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(AppKit.NSVariableStatusItemLength)
        m = AppKit.NSMenu.alloc().init()
        self.toggle_item = m.addItemWithTitle_action_keyEquivalent_("Start recording", "toggle:", "")
        self.voice_item = m.addItemWithTitle_action_keyEquivalent_("Voice narration", "voice:", "")
        m.addItem_(AppKit.NSMenuItem.separatorItem())
        m.addItemWithTitle_action_keyEquivalent_("Open recordings folder", "openFolder:", "")
        m.addItemWithTitle_action_keyEquivalent_("Quit Edit Recorder", "quit:", "")
        for it in m.itemArray(): it.setTarget_(self)
        self.item.setMenu_(m)
        self.start_tap(); self.refresh()
        json.dump({"accessibility": bool(AX.AXIsProcessTrusted()), "input_monitoring": bool(Quartz.CGPreflightListenEventAccess()),
                   "screen_recording": bool(Quartz.CGPreflightScreenCaptureAccess()), "python": sys.executable,
                   "checked": time.strftime("%Y-%m-%d %H:%M:%S")}, open(os.path.join(HERE, "perms.json"), "w"), indent=1)
        NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(0.5, self, "tick:", None, True)

    def start_tap(self):
        mask = (Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown) | Quartz.CGEventMaskBit(Quartz.kCGEventLeftMouseDown)
                | Quartz.CGEventMaskBit(Quartz.kCGEventRightMouseDown))
        def cb(proxy, typ, ev, refcon):
            if typ in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
                Quartz.CGEventTapEnable(self.tap, True); return ev
            try: R.on_event(typ, ev)
            except Exception as e: R.log("error", where="event", error=str(e)[:200])
            return ev
        self.cb = cb
        self.tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                           Quartz.kCGEventTapOptionListenOnly, mask, cb, None)
        if self.tap is None:
            notify("Edit Recorder", "Keys and clicks can't be logged until you allow Input Monitoring for it."); return
        src = Quartz.CFMachPortCreateRunLoopSource(None, self.tap, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetCurrent(), src, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(self.tap, True)

    def refresh(self):
        b = self.item.button()
        if not R.on: title, color = "○ REC", AppKit.NSColor.secondaryLabelColor()
        elif R.active: title, color = "● REC", AppKit.NSColor.systemRedColor()
        else: title, color = "❚❚ REC paused", AppKit.NSColor.systemOrangeColor()
        b.setAttributedTitle_(AppKit.NSAttributedString.alloc().initWithString_attributes_(title, {AppKit.NSForegroundColorAttributeName: color}))
        self.toggle_item.setTitle_("Stop recording" if R.on else "Start recording")
        self.voice_item.setState_(1 if R.voice else 0); self.voice_item.setEnabled_(not R.on)

    def toggle_(self, _):
        R.stop() if R.on else R.start(); self.refresh()

    def voice_(self, _):
        R.voice = not R.voice; self.refresh()

    def openFolder_(self, _):
        subprocess.Popen(["/usr/bin/open", ROOT if os.path.isdir(ROOT) else os.path.expanduser("~")])

    def quit_(self, _):
        R.stop(); AppKit.NSApp.terminate_(None)

    def tick_(self, _):
        if os.path.exists(CMD):
            c = open(CMD).read().strip(); os.remove(CMD)
            if c == "toggle" or (c == "start") != R.on: self.toggle_(None)
        try: R.tick()
        except Exception as e: R.log("error", where="tick", error=str(e)[:200])
        self.refresh()


if __name__ == "__main__":
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
    d = App.alloc().init(); app.setDelegate_(d); app.run()
