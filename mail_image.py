"""Render email content locally. Never fetch resources or execute active HTML."""
from html.parser import HTMLParser
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
import io, textwrap

class Layout(HTMLParser):
    def __init__(self):
        super().__init__()
        self.blocks, self.buf, self.table = [], [], None
        self.skip = 0

    def flush(self):
        text = ' '.join(''.join(self.buf).split())
        if text:
            self.blocks.append(text)
        self.buf = []

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in ('head','script','style'):
            self.skip += 1
        if self.skip:
            return
        if tag == 'table':
            if self.table is not None:
                raise ValueError('Nested table needs review')
            self.flush()
            self.table = []
        elif self.table is not None:
            if tag == 'tr':
                self.row = []
            elif tag in ('td','th'):
                a = dict(attrs)
                self.span = [int(a.get(k,'1')) for k in ('rowspan','colspan')]
                if not all(1 <= n <= 100 for n in self.span):
                    raise ValueError('Invalid span')
                self.buf = []
            elif tag in ('br','p','div'):
                self.buf.append(' ')
        elif tag in ('br','p','div','li','hr','h1','h2','h3','blockquote'):
            self.flush()

    def handle_endtag(self, tag):
        if tag in ('head','script','style'):
            self.skip = max(0,self.skip-1)
        elif self.skip:
            return
        elif tag in ('td','th') and self.table is not None:
            self.row.append((' '.join(''.join(self.buf).split()),*self.span))
            self.buf = []
        elif tag == 'tr' and self.table is not None:
            self.table.append(self.row)
        elif tag == 'table':
            self.blocks.append(self.table)
            self.table = None
            self.buf = []
        elif self.table is None and tag in ('p','div','li','h1','h2','h3','blockquote'):
            self.flush()

def grid(rows):
    # Carry the value of a vertically merged cell to each applicable row.
    cells = {}
    for y,row in enumerate(rows):
        x = 0
        for value,h,w in row:
            while (y,x) in cells:
                x += 1
            if x+w > 32 or y+h > len(rows):
                raise ValueError('Unsupported table geometry')
            for j in range(y,y+h):
                for k in range(x,x+w):
                    cells[j,k] = value if k == x else ''
            x += w
    n = max((x+1 for y,x in cells),default=0)
    return [[cells.get((y,x),'') for x in range(n)] for y in range(len(rows))]

def render(subject,body,html):
    if len(body)>500000:
        raise ValueError('Email too large')
    blocks = [subject]
    if html:
        parser = Layout()
        parser.feed(body)
        parser.close()
        if parser.table is not None:
            raise ValueError('Incomplete table')
        parser.flush()
        blocks.extend(parser.blocks)
    else:
        blocks.extend(body.splitlines())
    paths = ['/System/Library/Fonts/Supplemental/Courier New.ttf',
             '/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf',
             'C:/Windows/Fonts/cour.ttf']
    font = ImageFont.truetype(next(p for p in paths if Path(p).is_file()),20)
    unit = int(font.getlength('0')+1)
    width = 168
    lines = []
    def wrap(t,w):
        return textwrap.wrap(t,w,break_on_hyphens=False,replace_whitespace=False) or ['']
    for block in blocks:
        if isinstance(block,str):
            lines.extend([(s,False) for s in wrap(block,width)])
        elif block:
            rows = grid(block)
            sizes = [max(map(len,col)) or 1 for col in zip(*rows)]
            while sum(sizes)+3*len(sizes)>width:
                sizes[sizes.index(max(sizes))]-=1
            for row in rows:
                parts = [wrap(s,w) for s,w in zip(row,sizes)]
                band = [' | '.join((p[i] if i<len(p) else '').ljust(w)
                                    for p,w in zip(parts,sizes))
                        for i in range(max(map(len,parts)))]
                lines.append((band,True))
    groups = [[s] if not table else s for s,table in lines]
    page,used = [],0
    def output():
        im = Image.new('RGB',(width*unit+60,used+60),'white')
        draw = ImageDraw.Draw(im)
        y = 30
        for group in page:
            for line in group:
                draw.text((30,y),line,font=font,fill='#101820')
                y += 25
            draw.line((30,y+1,im.width-30,y+1),fill='#dce3ee')
            y += 2
        buf = io.BytesIO()
        im.save(buf,'PNG')
        return buf.getvalue()
    for group in groups:
        for i in range(0,len(group),80):
            chunk = group[i:i+80]
            size = 25*len(chunk)+2
            if used+size>2940:
                yield output()
                page,used = [],0
            page.append(chunk)
            used += size
    if page:
        yield output()
