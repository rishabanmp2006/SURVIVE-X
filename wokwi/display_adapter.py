"""Profile 2 display encoder for the Linux-owned SURVIVE-X application."""
from functools import lru_cache
import json
import re
import unicodedata
import zlib

from app import Action, Colors, DisplayAdapter, Screen

MAX_CHUNKS = 128
MAX_PAYLOAD = 160


def compact(value):
    return json.dumps(value, ensure_ascii=True, separators=(',', ':'), allow_nan=False)


def rgb565(color):
    r, g, b = color
    return (r >> 3) << 11 | (g >> 2) << 5 | (b >> 3)


def display_text(text):
    return _normalized_text(str(text))


@lru_cache(maxsize=256)
def _normalized_text(text):
    text = text.translate(str.maketrans({'•': '-', '°': 'o', '–': '-', '—': '-', '…': '...', '▶': '>', '◀': '<'}))
    text = re.sub(r'(?<!\w)\*\*(?=\S)(.+?)(?<=\S)\*\*(?!\w)', r'\1', text)
    text = re.sub(r'(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)', r'\1', text)
    text = re.sub(r'`([^`\n]+)`', r'\1', text)
    text = unicodedata.normalize('NFKD', text)
    return ''.join(c if 32 <= ord(c) <= 126 else '?' for c in text if not unicodedata.combining(c))


class TFTDisplay(DisplayAdapter):
    """GFX classic font has a measured six-pixel advance and eight-pixel height."""
    def __init__(self, handheld=False):
        self.handheld = handheld
        self.ops = []
        self.background = Colors.BG

    def measure_text(self, text, size='med'):
        return 6 * self.font_scale(size) * len(display_text(text))

    def font_scale(self, size):
        return 2 if self.handheld and size in ("large", "huge") else 1

    def wrap_text(self, text, width, size='med'):
        # The normalized classic font advances exactly six pixels per scale.
        columns = width // (6*self.font_scale(size))
        lines = []
        for paragraph in str(text).split('\n'):
            line = ''
            for char in display_text(paragraph):
                if line and len(line) + 1 > columns:
                    split = line.rfind(' ') + 1 or len(line)
                    lines.append(line[:split])
                    line = line[split:]
                line += char
            lines.append(line)
        return lines

    def clear(self, color=Colors.BG):
        self.ops = []
        self.background = color
        if color is not None:
            self.ops.append(['r', 0, 0, 320, 240, rgb565(color), None])

    def draw_wallpaper(self, x=0, y=0, w=320, h=240):
        if x == 0 and y == 0 and w == 320 and h == 240:
            self.ops = [['w', 0, 0, 320, 240]]
            self.background = Colors.BG
        else:
            self.ops.append(['w', x, y, w, h])

    def draw_rect(self, x, y, w, h, color, border_color=None, border_width=1, border_radius=0):
        bc = rgb565(border_color) if border_color else None
        if border_radius and border_radius > 0:
            self.ops.append(['R', x, y, w, h, rgb565(color), bc, min(15, int(border_radius))])
        else:
            self.ops.append(['r', x, y, w, h, rgb565(color), bc])

    def draw_line(self, x1, y1, x2, y2, color, width=1):
        self.ops.append(['l', max(0, min(x1, 319)), max(0, min(y1, 239)),
                         max(0, min(x2, 319)), max(0, min(y2, 239)), rgb565(color)])

    def draw_text(self, x, y, text, size='med', color=None, style='NORMAL'):
        text = display_text(text)
        scale = self.font_scale(size)
        text = text[:max(0, (320-x)//(6*scale))]
        if text and y + 8*scale <= 240:
            self.ops.append(['t', x, y, scale, rgb565(color or Colors.TEXT_WHITE), text])

    def draw_circle(self, cx, cy, radius, color, width=0):
        # The v1 navigation replay remains the authoritative arrow renderer.
        # Circles are represented by short line segments in profile 2.
        import math
        points = [(round(cx + radius*math.cos(i*math.pi/8)),
                   round(cy + radius*math.sin(i*math.pi/8))) for i in range(16)]
        for a, b in zip(points, points[1:] + points[:1]):
            self.draw_line(*a, *b, color)

    def draw_nav_arrow(self, cx, cy, radius, angle_deg, status, label):
        if (getattr(self, "local_arrow", False) and status == "OK" and angle_deg is not None
                and (cx, cy, radius) in ((259, 100, 40), (160, 100, 38), (160, 98, 52), (160, 102, 55)) and label != "NORTH"):
            color = Colors.GREEN if abs(angle_deg)<15 else Colors.CYAN if abs(angle_deg)<90 else Colors.AMBER
            self.ops.append(['a', round(angle_deg), rgb565(color), rgb565(self.background or Colors.BG),
                             (self.arrow_tick + self.arrow_ttl_ms) & 0xffffffff, cx, cy, radius])
            return
        super().draw_nav_arrow(cx, cy, radius, angle_deg, status, label)

    def draw_polygon(self, points, color, width=0):
        if len(points) == 7 and not width:
            self.ops.append(['p', rgb565(color), *[list(p) for p in points]])
        else:
            for a, b in zip(points, points[1:] + points[:1]):
                self.draw_line(*a, *b, color)

    def present(self):
        pass


class ProtocolEncoder:
    def __init__(self, session='survivex'):
        if not session or len(session.encode()) > 23:
            raise ValueError('invalid session')
        self.session = session
        self.seq = 0
        self.frame_id = 0

    def packet(self, kind, body, now=0):
        self.seq += 1
        return compact({'v': 1, 'session': self.session, 'seq': self.seq,
                        't_ms': now, 'kind': kind, 'body': body})

    def hello(self, now=0):
        return self.packet('hello', {'width': 320, 'height': 240, 'color': 'RGB565',
            'font': 'gfx-classic-6x8-ascii', 'max_payload': 160, 'watchdog_ms': 1000,
            'profile': 2}, now)

    def frame(self, app, now=0):
        display = TFTDisplay(handheld=bool(getattr(app, "handheld", None)))
        app.render(display)
        lines = [compact(op) for op in display.ops]
        if not lines or len(lines) > MAX_CHUNKS or any(len(line.encode()) > MAX_PAYLOAD for line in lines):
            raise ValueError('frame exceeds receiver limits')
        screen = ('AI_CHAT' if app.current_screen in (Screen.ASSISTANT_INFO, Screen.AI_KEYBOARD)
                  else 'HOME' if app.current_screen in (Screen.HOME, getattr(Screen, 'STARTUP', None))
                  else 'NAVIGATION' if app.current_screen == Screen.NAVIGATION else 'PLACES')
        self.frame_id += 1
        fid = self.frame_id
        yield self.packet('frame_begin', {'frame_id': fid, 'base_frame_id': None,
                          'chunks': len(lines), 'screen': screen}, now)
        for index, line in enumerate(lines):
            yield self.packet('draw', {'frame_id': fid, 'index': index, 'payload': line}, now)
        yield self.packet('frame_end', {'frame_id': fid, 'chunks': len(lines),
                          'checksum': zlib.crc32((screen+'\n'+'\n'.join(lines)+'\n').encode())}, now)


def dispatch_action(app, line):
    """Apply a validated receiver action envelope to the same application state."""
    if len(line.encode()) > 640:
        raise ValueError('action too long')
    msg = json.loads(line)
    if msg.get('v') != 1 or msg.get('kind') != 'action' or msg.get('session') != 'adapter':
        raise ValueError('invalid action envelope')
    action = msg.get('body', {}).get('action')
    if action not in ('UP', 'DOWN', 'LEFT', 'RIGHT', 'SELECT', 'BACK'):
        raise ValueError('invalid action')
    app.handle_action(Action[action])


class ActionReceiver:
    def __init__(self):
        self.last_seq = 0

    def receive(self, app, line):
        msg = json.loads(line)
        seq = msg.get('seq')
        if type(seq) is not int or seq <= self.last_seq:
            raise ValueError('stale or invalid action sequence')
        dispatch_action(app, line)
        self.last_seq = seq


def bounds(op):
    kind = op[0]
    if kind in ('r', 'R', 'w'):
        return op[1], op[2], op[1]+op[3], op[2]+op[4]
    if kind == 't':
        return op[1], op[2], op[1]+6*op[3]*len(op[5]), op[2]+8*op[3]
    if kind == 'l':
        return min(op[1], op[3]), min(op[2], op[4]), max(op[1], op[3])+1, max(op[2], op[4])+1
    if kind == 'a':
        if len(op) >= 7:
            x, y = max(0,min(239,op[5]-40)), max(0,min(159,op[6]-40))
            return x, y, x+81, y+81
        return 219, 60, 300, 141
    if kind == 'p':
        return (min(p[0] for p in op[2:]), min(p[1] for p in op[2:]),
                max(p[0] for p in op[2:])+1, max(p[1] for p in op[2:])+1)
    raise ValueError('unsupported primitive')


def intersects(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def region_delta(old, new, damage=()):
    """Reconstruct changed rectangles from the complete new drawing stack.

    When an intersecting primitive would need clipping other than a plain filled
    rectangle, return None so the caller can send a full frame instead.
    """
    # Most live updates replace a few commands at the same stack indices.
    # Disjoint insertions/deletions use the conservative middle span.
    end = min(len(old), len(new))
    first = 0
    while first < end and old[first] == new[first]:
        first += 1
    if not damage and first == end and len(old) == len(new):
        return []
    i, j = len(old), len(new)
    while i > first and j > first and old[i-1] == new[j-1]:
        i -= 1
        j -= 1
    previous, current = old[first:i], new[first:j]
    if len(previous) == len(current):
        pairs = [(a,b) for a,b in zip(previous,current) if a != b]
        if not damage and all(a[0] == b[0] == 'a' and bounds(a) == bounds(b) for a,b in pairs):
            return [b for a,b in pairs]
        regions = []
        for a, b in pairs:
            if a[0] == 't' and a[:5] == b[:5]:
                # Unchanged glyph cells do not need background restoration.
                prefix = 0
                for left, right in zip(a[5], b[5]):
                    if left != right:
                        break
                    prefix += 1
                x, y, right, bottom = bounds(max((a,b), key=lambda op: len(op[5])))
                regions.append((x + prefix*6*a[3], y, right, bottom))
            else:
                regions.extend((bounds(a), bounds(b)))
    else:
        regions = [bounds(op) for op in previous + current]
    for rect in damage:
        # The MCU feedback ring can overlay a glyph. Restore its full cell row.
        regions.append(rect)
        regions.extend(bounds(op) for op in new if op[0] not in ('r', 'R', 'w') and intersects(rect, bounds(op)))
    merged = []
    for region in regions:
        index = 0
        while index < len(merged):
            other = merged[index]
            adjacent = region[1::2] == other[1::2] and (region[0] == other[2] or region[2] == other[0])
            if intersects(region, other) or adjacent:
                merged.pop(index)
                region = (min(region[0],other[0]), min(region[1],other[1]),
                          max(region[2],other[2]), max(region[3],other[3]))
                index = 0
            else:
                index += 1
        merged.append(region)
    def _op_covers_flat(op, reg):
        kind = op[0]
        if kind in ('r', 'w'):
            return op[1] <= reg[0] and op[2] <= reg[1] and op[1] + op[3] >= reg[2] and op[2] + op[4] >= reg[3]
        if kind == 'R':
            rad = op[7]
            return ((op[1] + rad <= reg[0] and reg[2] <= op[1] + op[3] - rad and op[2] <= reg[1] and reg[3] <= op[2] + op[4]) or
                    (op[1] <= reg[0] and reg[2] <= op[1] + op[3] and op[2] + rad <= reg[1] and reg[3] <= op[2] + op[4] - rad))
        return False

    result = []
    for region in merged:
        # Opaque fills hide every earlier layer inside this dirty rectangle.
        start = 0
        for idx in range(len(new)-1, -1, -1):
            if _op_covers_flat(new[idx], region):
                start = idx
                break
        for op in new[start:]:
            rect = bounds(op)
            if not intersects(rect, region):
                continue
            inside = (rect[0]>=region[0] and rect[1]>=region[1] and
                      rect[2]<=region[2] and rect[3]<=region[3])
            if inside:
                result.append(op)
            elif op[0] == 'w':
                x1=max(rect[0],region[0]); y1=max(rect[1],region[1])
                x2=min(rect[2],region[2]); y2=min(rect[3],region[3])
                result.append(['w', x1, y1, x2-x1, y2-y1])
            elif op[0] in ('r', 'R'):
                if op[0] == 'R' and not _op_covers_flat(op, (max(rect[0], region[0]), max(rect[1], region[1]), min(rect[2], region[2]), min(rect[3], region[3]))):
                    return None
                x1=max(rect[0],region[0]); y1=max(rect[1],region[1])
                x2=min(rect[2],region[2]); y2=min(rect[3],region[3])
                result.append(['r',x1,y1,x2-x1,y2-y1,op[5],None])
                if op[6] is not None:
                    l,t,r,b = rect
                    rad = op[7] if op[0] == 'R' else 0
                    for edge in ((l+rad,t,r-rad,t+1),(l+rad,b-1,r-rad,b),(l,t+rad,l+1,b-rad),(r-1,t+rad,r,b-rad)):
                        if edge[0] < edge[2] and edge[1] < edge[3] and intersects(edge,region):
                            x,y=max(edge[0],x1),max(edge[1],y1)
                            result.append(['r',x,y,min(edge[2],x2)-x,min(edge[3],y2)-y,op[6],None])
            elif op[0] == 't' and region[1] <= rect[1] and rect[3] <= region[3]:
                left, right = max(region[0],rect[0])-rect[0], min(region[2],rect[2])-rect[0]
                cell = 6*op[3]
                if left % cell or right % cell:
                    return None
                result.append(['t',rect[0]+left,rect[1],op[3],op[4],op[5][left//cell:right//cell]])
            else:
                return None
    if len(result)>MAX_CHUNKS:
        return None
    return result


def pack_ops(ops):
    """Group ordered primitives into bounded profile 3 draw payloads."""
    groups = []
    group = []
    size = 5  # ["b"] plus a comma per item
    for op in ops:
        line = compact(op)
        line_size = len(line.encode())
        if line_size > MAX_PAYLOAD:
            raise ValueError('payload exceeds receiver limits')
        if group and size + 1 + line_size > MAX_PAYLOAD:
            groups.append('["b",' + ','.join(group) + ']' if len(group) > 1 else group[0])
            group = []
            size = 5
        group.append(line)
        size += 1 + line_size
    if group:
        groups.append('["b",' + ','.join(group) + ']' if len(group) > 1 else group[0])
    return groups



class IncrementalEncoder(ProtocolEncoder):
    """The caller must acknowledge each returned frame before using it as a base."""
    def __init__(self, session='survivex'):
        super().__init__(session)
        self.baseline = None
        self.pending = None
        self.acknowledged = 0
        self.feedback_damage = []

    def hello(self, now=0, controls=False, joy_enabled=None, enc_enabled=None):
        body = {'width':320, 'height':240, 'color':'RGB565',
            'font':'gfx-classic-6x8-ascii', 'max_payload':160, 'watchdog_ms':1000,
            'profile':3, 'controls':bool(controls), 'touch':getattr(self,'touch_enabled',False)}
        if joy_enabled is not None:
            body['joy_enabled'] = bool(joy_enabled)
        if enc_enabled is not None:
            body['enc_enabled'] = bool(enc_enabled)
        if getattr(self, 'touch_affine', None):
            body['touch_cal'] = self.touch_affine
        return self.packet('hello', body, now)

    def acknowledge(self, frame_id):
        if self.pending and self.pending[0] == frame_id:
            self.acknowledged, self.baseline = frame_id, self.pending[1:]
            self.pending = None
            return True
        return False

    def ping(self, now=0):
        if not self.baseline:
            raise ValueError('no acknowledged frame')
        return self.packet('ping', {'frame_id':self.acknowledged}, now)

    def frame(self, app, now=0):
        if self.pending:
            raise ValueError('frame awaiting acknowledgment')
        display = TFTDisplay(handheld=bool(getattr(app, "handheld", None)))
        display.local_arrow = getattr(self, 'local_arrow', False)
        display.arrow_tick = now
        display.arrow_ttl_ms = 2500
        app.render(display)
        screen = ('AI_CHAT' if app.current_screen in (Screen.ASSISTANT_INFO, Screen.AI_KEYBOARD)
                  else 'HOME' if app.current_screen in (Screen.HOME, getattr(Screen, 'STARTUP', None))
                  else 'NAVIGATION' if app.current_screen == Screen.NAVIGATION else 'PLACES')
        full = display.ops
        if not full or len(full)>MAX_CHUNKS:
            raise ValueError('frame exceeds receiver limits')
        delta = None
        if self.baseline and self.baseline[0] == screen:
            delta = region_delta(self.baseline[1], full, self.feedback_damage)
        if delta == []:
            return None
        # Reuse packed payloads. Prefer fewer RPC records, then fewer payload bytes.
        # Each draw has the same envelope fields in either mode.
        use_delta = False
        if delta and len(delta) < len(full) // 2:
            lines = pack_ops(delta)
            use_delta = True
        else:
            lines = pack_ops(full)
            if delta:
                candidate = pack_ops(delta)
                if (len(candidate), sum(map(len,candidate))) < (len(lines), sum(map(len,lines))):
                    lines = candidate
                    use_delta = True
        self.frame_id += 1
        fid = self.frame_id
        base = self.acknowledged if use_delta else 0
        mode = 'DELTA' if use_delta else 'FULL'
        crc = zlib.crc32((screen+'\n'+mode+'\n'+str(base)+'\n'+'\n'.join(lines)+'\n').encode())
        packets = [self.packet('frame_begin', {'frame_id':fid, 'base_frame_id':base if use_delta else None,
                    'chunks':len(lines), 'screen':screen, 'mode':mode}, now)]
        packets.extend(self.packet('draw', {'frame_id':fid,'index':i,'payload':line}, now)
                       for i,line in enumerate(lines))
        packets.append(self.packet('frame_end', {'frame_id':fid,'chunks':len(lines),'checksum':crc}, now))
        self.feedback_damage.clear()
        self.pending = (fid, screen, full)
        return packets
