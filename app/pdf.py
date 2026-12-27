"""A very small PDF writer: text, lines, boxes and shapes. No dependencies."""
import zlib

W, H = 595.28, 841.89
_R = [278,278,355,556,556,889,667,191,333,333,389,584,278,333,278,278]+[556]*10+[278,278,584,584,584,556,1015,667,667,722,722,667,611,778,722,278,500,667,556,833,722,778,667,778,722,667,611,722,667,944,667,667,611,278,278,278,469,556,333,556,556,500,556,556,278,556,556,222,222,500,222,833,556,556,556,556,333,500,278,556,500,722,500,500,500,334,260,334,584]
_B = [278,333,474,556,556,889,722,238,333,333,389,584,278,333,278,278]+[556]*10+[333,333,584,584,584,611,975,722,722,722,722,667,611,778,722,278,556,722,611,833,722,778,667,778,722,667,611,722,667,944,667,667,611,333,278,333,584,556,333,556,611,556,611,556,333,611,611,278,278,556,278,889,611,611,611,611,389,556,333,611,556,778,556,556,500,389,280,389,584]


def width(s, size, bold=False):
    t = _B if bold else _R
    return sum(t[ord(c) - 32] if 32 <= ord(c) < 127 else 556 for c in s) * size / 1000


def _c(hexs):
    return '%.3f %.3f %.3f' % tuple(int(hexs[i:i + 2], 16) / 255 for i in (1, 3, 5))


class PDF:
    """Coordinates run from the top left, in points."""

    def __init__(self, title):
        self.title, self.pages = title, []

    def page(self):
        self.o = []
        self.pages.append(self.o)

    def text(self, x, y, s, size=9, color='#191919', bold=False, align='l'):
        s = str(s)
        if align != 'l':
            w = width(s, size, bold)
            x -= w if align == 'r' else w / 2
        b = s.encode('cp1252', 'replace').replace(b'\\', b'\\\\').replace(b'(', b'\\(').replace(b')', b'\\)')
        self.o.append(b'BT %s rg /F%d %.2f Tf %.2f %.2f Td (%s) Tj ET' % (_c(color).encode(), 2 if bold else 1, size, x, H - y, b))

    def wrap(self, x, y, s, w, size=9, color='#191919', lead=1.42):
        line = ''
        for word in s.split():
            t = (line + ' ' + word).strip()
            if width(t, size) > w and line:
                self.text(x, y, line, size, color)
                y += size * lead
                line = word
            else:
                line = t
        if line:
            self.text(x, y, line, size, color)
            y += size * lead
        return y

    def line(self, x1, y1, x2, y2, color='#e7e7e7', w=.7, dash=None):
        d = '[%g %g] 0 d' % dash if dash else '[] 0 d'
        self.o.append(('%s RG %.2f w %s %.2f %.2f m %.2f %.2f l S' % (_c(color), w, d, x1, H - y1, x2, H - y2)).encode())

    def rect(self, x, y, w, h, color):
        self.o.append(('%s rg %.2f %.2f %.2f %.2f re f' % (_c(color), x, H - y - h, w, h)).encode())

    def poly(self, pts, fill=None, stroke=None, w=1):
        if len(pts) < 2:
            return
        p = ' '.join('%.2f %.2f %s' % (x, H - y, 'l' if i else 'm') for i, (x, y) in enumerate(pts))
        self.o.append(('%s rg %s h f' % (_c(fill), p) if fill else '%s RG %.2f w [] 0 d 1 j %s S' % (_c(stroke), w, p)).encode())

    def bytes(self):
        n = len(self.pages)
        esc = self.title.encode('cp1252', 'replace').replace(b'\\', b'').replace(b'(', b'').replace(b')', b'')
        objs = [b'<</Type/Catalog/Pages 2 0 R/ViewerPreferences<</DisplayDocTitle true>>>>',
                b'<</Type/Pages/Count %d/Kids[%s]>>' % (n, b' '.join(b'%d 0 R' % (6 + 2 * i) for i in range(n))),
                b'<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>',
                b'<</Type/Font/Subtype/Type1/BaseFont/Helvetica-Bold/Encoding/WinAnsiEncoding>>',
                b'<</Title(%s)/Producer(Voltlark)>>' % esc]
        for i, o in enumerate(self.pages):
            s = zlib.compress(b'\n'.join(o))
            objs.append(b'<</Type/Page/Parent 2 0 R/MediaBox[0 0 %.2f %.2f]/Resources<</Font<</F1 3 0 R/F2 4 0 R>>>>/Contents %d 0 R>>' % (W, H, 7 + 2 * i))
            objs.append(b'<</Length %d/Filter/FlateDecode>>stream\n%s\nendstream' % (len(s), s))
        out, at = b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n', []
        for i, b in enumerate(objs):
            at.append(len(out))
            out += b'%d 0 obj\n%s\nendobj\n' % (i + 1, b)
        x = len(out)
        out += b'xref\n0 %d\n0000000000 65535 f \n' % (len(objs) + 1) + b''.join(b'%010d 00000 n \n' % a for a in at)
        return out + b'trailer<</Size %d/Root 1 0 R/Info 5 0 R>>\nstartxref\n%d\n%%%%EOF\n' % (len(objs) + 1, x)
