"""WebKitGTK 4.1 on a private X display. Click real screen coordinates."""
import json
import subprocess
import sys
import time
from pathlib import Path

import gi
gi.require_version('Gtk', '3.0')
gi.require_version('WebKit2', '4.1')
from gi.repository import Gtk, WebKit2, GLib

url, directory = sys.argv[1:]
window = Gtk.Window()
window.set_decorated(False)
window.set_default_size(1024, 900)
window.move(0, 0)
view = WebKit2.WebView.new_with_context(WebKit2.WebContext.new_ephemeral())
window.add(view)
window.show_all()
window.present()
view.grab_focus()
view.load_uri(url)
deadline = time.monotonic() + 220
failed = True

def poll():
    view.evaluate_javascript('JSON.stringify(window.p7 || {})', -1, None, None, None, step, None)
    return False

def step(view, result, _):
    global failed
    try:
        command = json.loads(view.evaluate_javascript_finish(result).to_string())
        if time.monotonic() > deadline:
            raise RuntimeError('WebKit timed out')
        if 'error' in command:
            raise RuntimeError(command['error'])
        if 'done' in command:
            print('WebKitGTK', WebKit2.get_major_version(), WebKit2.get_minor_version(),
                  WebKit2.get_micro_version(), command['done'], flush=True)
            failed = False
            Gtk.main_quit()
            return
        if 'size' in command:
            window.resize(command['size'], 900)
        if 'shot' in command:
            subprocess.run(['import', '-window', 'root', '-crop', f'{window.get_size()[0]}x900+0+0',
                            str(Path(directory) / (command['shot'] + '.png'))], check=True)
        if 'key' in command:
            subprocess.run(['xdotool', 'key', command['key'].replace('Control','ctrl').replace('Alt','alt')], check=True)
        if 'click' in command:
            subprocess.run(['xdotool', 'mousemove', *map(str, command['click']), 'click', '1'], check=True)
        if command:
            view.evaluate_javascript('window.next();void 0', -1, None, None, None, None, None)
        GLib.timeout_add(35, poll)
    except Exception as error:
        print(error, file=sys.stderr, flush=True)
        Gtk.main_quit()

GLib.timeout_add(400, poll)
Gtk.main()
sys.exit(int(failed))
