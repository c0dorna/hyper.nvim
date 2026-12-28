#!/usr/bin/env python3
"""Take the README's screenshots.

Neovim hands its own render output to any client that attaches as a UI: `grid_line` events carrying
each cell's text and a highlight id, and `hl_attr_define` events carrying the colours behind those
ids. That is the same stream a terminal receives and paints, so capturing it and drawing the cells
with a monospace font gives a true frame of what the colorscheme looks like, without needing a
terminal or a display. The one thing a terminal draws for itself is the cursor cell, so this draws
that from the cursor's own highlight.

Needs: nvim, Pillow, and a monospace TTF. Nothing else.

Usage: python3 capture.py [scene ...]   (default: every scene)
"""
import os
import struct
import subprocess
import sys
import threading
import time

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
COLS, ROWS = 100, 30
CW, CH, SIZE = 14, 30, 24                           # cell and font size in pixels
FONT = next((p for p in (
    '/usr/share/fonts/TTF/IosevkaNerdFontMono-Regular.ttf',
    '/usr/share/fonts/TTF/JetBrainsMonoNerdFontMono-Regular.ttf',
    '/usr/share/fonts/TTF/DejaVuSansMono.ttf',
    '/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf',
) if os.path.exists(p)), None)
FACES = {(False, False): 'Regular', (True, False): 'Bold', (False, True): 'Italic', (True, True): 'BoldItalic'}


def fonts():
    """One font per (bold, italic) pair, falling back to regular for a face the family lacks."""
    paths = {k: FONT.replace('Regular', v) for k, v in FACES.items()}
    return {k: ImageFont.truetype(p if os.path.exists(p) else FONT, SIZE) for k, p in paths.items()}


# ----------------------------------------------------------------- msgpack, only what nvim uses

def pack(o):
    if o is None:
        return b'\xc0'
    if o is True:
        return b'\xc3'
    if o is False:
        return b'\xc2'
    if isinstance(o, int):
        if 0 <= o < 128:
            return struct.pack('B', o)
        if -32 <= o < 0:
            return struct.pack('b', o)
        if -0x80000000 <= o < 0x80000000:
            return b'\xd2' + struct.pack('>i', o)
        return b'\xd3' + struct.pack('>q', o)
    if isinstance(o, float):
        return b'\xcb' + struct.pack('>d', o)
    if isinstance(o, str):
        b = o.encode()
        if len(b) < 32:
            return struct.pack('B', 0xa0 | len(b)) + b
        return b'\xda' + struct.pack('>H', len(b)) + b
    if isinstance(o, (list, tuple)):
        head = struct.pack('B', 0x90 | len(o)) if len(o) < 16 else b'\xdc' + struct.pack('>H', len(o))
        return head + b''.join(pack(x) for x in o)
    if isinstance(o, dict):
        head = struct.pack('B', 0x80 | len(o)) if len(o) < 16 else b'\xde' + struct.pack('>H', len(o))
        return head + b''.join(pack(k) + pack(v) for k, v in o.items())
    raise TypeError(type(o))


class Reader:
    """Pulls one msgpack value at a time off a blocking stream."""

    def __init__(self, f):
        self.f = f

    def take(self, n):
        out = b''
        while len(out) < n:
            chunk = self.f.read(n - len(out))
            if not chunk:
                raise EOFError
            out += chunk
        return out

    def n(self, fmt, size):
        return struct.unpack(fmt, self.take(size))[0]

    def read(self):
        b = self.take(1)[0]
        if b < 0x80:
            return b
        if b >= 0xe0:
            return b - 256
        if 0x80 <= b <= 0x8f:
            return {self.read(): self.read() for _ in range(b & 0xf)}
        if 0x90 <= b <= 0x9f:
            return [self.read() for _ in range(b & 0xf)]
        if 0xa0 <= b <= 0xbf:
            return self.take(b & 0x1f).decode('utf-8', 'replace')
        if b == 0xc0:
            return None
        if b == 0xc2:
            return False
        if b == 0xc3:
            return True
        if b == 0xc4:
            return self.take(self.n('>B', 1))
        if b == 0xc5:
            return self.take(self.n('>H', 2))
        if b == 0xc6:
            return self.take(self.n('>I', 4))
        if b in (0xc7, 0xc8, 0xc9):                               # ext: buffer and window handles
            size = self.n(*{0xc7: ('>B', 1), 0xc8: ('>H', 2), 0xc9: ('>I', 4)}[b])
            self.take(1)
            return self.take(size)
        if b == 0xca:
            return self.n('>f', 4)
        if b == 0xcb:
            return self.n('>d', 8)
        if b in (0xcc, 0xcd, 0xce, 0xcf):
            return self.n(*{0xcc: ('>B', 1), 0xcd: ('>H', 2), 0xce: ('>I', 4), 0xcf: ('>Q', 8)}[b])
        if b in (0xd0, 0xd1, 0xd2, 0xd3):
            return self.n(*{0xd0: ('>b', 1), 0xd1: ('>h', 2), 0xd2: ('>i', 4), 0xd3: ('>q', 8)}[b])
        if b in (0xd4, 0xd5, 0xd6, 0xd7, 0xd8):                   # fixext
            size = 1 << (b - 0xd4)
            self.take(1)
            return self.take(size)
        if b in (0xd9, 0xda, 0xdb):
            return self.take(self.n(*{0xd9: ('>B', 1), 0xda: ('>H', 2), 0xdb: ('>I', 4)}[b])).decode('utf-8', 'replace')
        if b in (0xdc, 0xdd):
            return [self.read() for _ in range(self.n(*{0xdc: ('>H', 2), 0xdd: ('>I', 4)}[b]))]
        if b in (0xde, 0xdf):
            return {self.read(): self.read() for _ in range(self.n(*{0xde: ('>H', 2), 0xdf: ('>I', 4)}[b]))}
        raise ValueError(f'msgpack byte {b:#x}')


# ----------------------------------------------------------------- the screen nvim is drawing

class Screen:
    def __init__(self, cols, rows):
        self.cols, self.rows = cols, rows
        self.clear()
        self.hl = {0: {}}
        self.fg, self.bg = 0xd0d0d0, 0x101010
        self.cursor = (0, 0)
        self.cursor_hl = 0
        self.modes = []
        self.lock = threading.Lock()

    def clear(self):
        self.cells = [[(' ', 0) for _ in range(self.cols)] for _ in range(self.rows)]

    def handle(self, events):
        with self.lock:
            for ev in events:
                fn = getattr(self, '_' + ev[0], None)
                if fn:
                    for args in ev[1:]:
                        fn(*args)

    def _grid_resize(self, _g, cols, rows):
        self.cols, self.rows = cols, rows
        self.clear()

    def _grid_clear(self, _g):
        self.clear()

    def _default_colors_set(self, fg, bg, *_):
        if fg >= 0:
            self.fg = fg
        if bg >= 0:
            self.bg = bg

    def _hl_attr_define(self, hid, rgb, *_):
        self.hl[hid] = rgb

    def _mode_info_set(self, _enabled, modes):
        self.modes = modes

    def _mode_change(self, _name, idx):
        if idx < len(self.modes):
            self.cursor_hl = self.modes[idx].get('attr_id', 0)

    def _grid_cursor_goto(self, _g, row, col):
        self.cursor = (row, col)

    def _grid_scroll(self, _g, top, bot, left, right, rows, _cols):
        rng = range(top, bot - rows) if rows > 0 else range(bot - 1, top - rows - 1, -1)
        for y in rng:
            self.cells[y][left:right] = self.cells[y + rows][left:right]

    def _grid_line(self, _g, row, col, cells, *_):
        hid = 0
        for cell in cells:
            text = cell[0]
            if len(cell) > 1:
                hid = cell[1]
            for _ in range(cell[2] if len(cell) > 2 else 1):
                if col < self.cols and row < self.rows:
                    self.cells[row][col] = (text, hid)
                col += 1

    def snapshot(self):
        with self.lock:
            return ([row[:] for row in self.cells], dict(self.hl), self.fg, self.bg,
                    self.cursor, self.cursor_hl)


def rgb(v):
    return ((v >> 16) & 255, (v >> 8) & 255, v & 255)


def draw(shot, faces):
    cells, hl, dfg, dbg, cursor, chl = shot
    rows, cols = len(cells), len(cells[0])
    img = Image.new('RGB', (cols * CW, rows * CH), rgb(dbg))
    d = ImageDraw.Draw(img)
    for y, line in enumerate(cells):
        for x, (text, hid) in enumerate(line):
            a = hl.get(hid, {})
            fg, bg = a.get('foreground', dfg), a.get('background', dbg)
            if a.get('reverse'):
                fg, bg = bg, fg
            if (y, x) == cursor:
                ca = hl.get(chl, {})
                # a cursor highlight that only reverses takes the cell's own colours
                bg = ca.get('background', ca.get('foreground', fg))
                fg = ca.get('foreground', dbg) if 'background' in ca else dbg
            if bg != dbg or (y, x) == cursor:
                d.rectangle([x * CW, y * CH, (x + 1) * CW - 1, (y + 1) * CH - 1], fill=rgb(bg))
            if text and text != ' ':
                d.text((x * CW, y * CH + 1), text, fill=rgb(fg),
                       font=faces[bool(a.get('bold')), bool(a.get('italic'))])
            if a.get('underline'):
                d.line([x * CW, (y + 1) * CH - 3, (x + 1) * CW - 1, (y + 1) * CH - 3], fill=rgb(a.get('special', fg)), width=2)
    return img


# ----------------------------------------------------------------- the client

class Nvim:
    def __init__(self, argv):
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, cwd=ROOT)
        self.screen = Screen(COLS, ROWS)
        self.msgid, self.replies = 0, {}
        self.lock = threading.Lock()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        r = Reader(self.p.stdout)
        try:
            while True:
                m = r.read()
                if m[0] == 1:
                    self.replies[m[1]] = (m[2], m[3])
                elif m[0] == 2 and m[1] == 'redraw':
                    self.screen.handle(m[2])
        except (EOFError, ValueError, struct.error):
            pass

    def call(self, method, *args):
        with self.lock:
            self.msgid += 1
            mid = self.msgid
            self.p.stdin.write(pack([0, mid, method, list(args)]))
            self.p.stdin.flush()
        for _ in range(4000):
            if mid in self.replies:
                err, res = self.replies.pop(mid)
                if err:
                    raise RuntimeError(f'{method}: {err}')
                return res
            time.sleep(.005)
        raise TimeoutError(method)

    def lua(self, src):
        return self.call('nvim_exec_lua', src, [])

    def close(self):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        self.p.terminate()
        self.p.wait(timeout=5)


SETUP = '''
vim.opt.number = true
vim.opt.wrap = false
vim.opt.laststatus = 2
vim.opt.ruler = false
vim.opt.showcmd = false
vim.opt.showmode = false
vim.opt.swapfile = false
vim.cmd('colorscheme hyper')
'''

# Every scene is a real buffer: this repository's own files, or the fixture beside this script.
SCENES = {
    'lua': '''
        vim.cmd('edit lua/hyper/engine.lua | vsplit lua/hyper/init.lua | normal! 21G')
    ''',
    'c': '''
        vim.cmd('edit .github/assets/demo.c | normal! 12G')
        vim.treesitter.start()
    ''',
    'search': '''
        vim.cmd('edit .github/assets/demo.c')
        vim.treesitter.start()
        vim.fn.setreg('/', 'quail')
        vim.opt.hlsearch = true
        vim.cmd('normal! 22GV3j')
    ''',
}


def main(names):
    assert FONT, 'no monospace TTF found'
    faces = fonts()
    for name in names:
        nv = Nvim(['nvim', '--embed', '--clean', '--cmd', f'set rtp^={ROOT}'])
        nv.call('nvim_ui_attach', COLS, ROWS, {'rgb': True, 'ext_linegrid': True})
        nv.lua(SETUP)
        nv.lua(SCENES[name])
        nv.lua("vim.api.nvim_echo({}, false, {}) vim.cmd('redraw')")
        time.sleep(.5)
        path = os.path.join(HERE, f'{name}.png')
        draw(nv.screen.snapshot(), faces).save(path, optimize=True)
        nv.close()
        print(f'{name:8} {os.path.getsize(path) / 1024:6.0f} KiB')


if __name__ == '__main__':
    main(sys.argv[1:] or list(SCENES))
