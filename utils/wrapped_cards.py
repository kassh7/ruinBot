"""Render deterministic, mobile-first infographic cards with bundled fonts."""
from datetime import datetime
from io import BytesIO
from functools import lru_cache
import math
import unicodedata

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageEnhance, ImageChops
from utils.wrapped import CUSTOM_EMOJI, DAYS, MONTHS, ranked
from utils.wordcloud import BUDAPEST, FONT_PATH
from utils.wrapped_emoji import emoji_rankings, sticker_rankings

SIZE = (1080, 1350)
INK = "#F6F7FF"
MUTED = "#B7C7DA"
BG = "#071421"
PANEL = "#0B1E31"
PALETTES = ("#8FDEF5", "#B5F1DA", "#E6CEFF", "#FFC8B0", "#8FE8E2",
            "#BBCDFF", "#A9E9FF", "#E6C6F0", "#FFE2AC", "#A9C9FF")


# Two NASA/JPL mission images bundled as backgrounds; see res/wrapped/CREDITS.md.
ART_ROOT = FONT_PATH.parent / "wrapped"


@lru_cache(maxsize=2)
def source_art(name):
    with Image.open(ART_ROOT / name) as image:
        return image.convert("RGB")


def space_background(number):
    # Full-bleed real astronomical photography. Dark navy tint and quiet
    # centre keep the card data legible; only the photo positioning varies.
    nebula=source_art("nebula.jpg")
    if number%2==0:
        nebula=ImageOps.mirror(nebula)
    center=(.25+.12*((number-1)%5),.40+.10*(number%3))
    im=ImageOps.fit(nebula,SIZE,Image.Resampling.LANCZOS,centering=center)
    if number in {1,4,7,10}:
        planet=source_art("saturn.jpg")
        planet=ImageOps.contain(planet,(900,555),Image.Resampling.LANCZOS)
        foreground=Image.new("RGB",SIZE,"black")
        foreground.paste(planet,(190,880 if number in {1,7} else 610))
        im=ImageChops.lighter(im,foreground)
    im=ImageEnhance.Color(im).enhance(.50)
    return Image.blend(im,Image.new("RGB",SIZE,BG),.57)


def spacecraft_doodle(kind, size=142):
    """Original, fictional tiny ink-and-paper spacecraft stickers.

    Draw at 2x resolution for crisp outlines. The silhouettes are deliberately
    distinct from any named franchise: petal panels, split fins, a ring habitat,
    and a bulb-nose explorer.
    """
    img=Image.new("RGBA",(320,300),(0,0,0,0))
    d=ImageDraw.Draw(img)
    black="#0A0B0D"; white="#FFFFFF"; grey="#C7D3DD"
    if kind==0:  # quad-fin explorer
        for pts in [[(148,130),(58,38),(30,45),(97,144)],
                    [(172,130),(262,38),(290,45),(223,144)],
                    [(145,166),(40,235),(28,213),(99,160)],
                    [(175,166),(280,235),(292,213),(221,160)]]:
            d.polygon(pts,fill=white,outline=black,width=8)
        d.rounded_rectangle((123,55,197,245),36,fill=white,outline=black,width=9)
        d.ellipse((137,97,183,145),fill=grey,outline=black,width=7)
        d.line((160,157,160,197),fill=black,width=7)
        d.ellipse((144,164,151,171),fill=black);d.ellipse((169,164,176,171),fill=black)
    elif kind==1:  # curved-petal fighter
        for x in (20,238):
            d.rounded_rectangle((x,46,x+62,254),28,fill=white,outline=black,width=8)
            d.line((x+14,95,x+48,95),fill=black,width=6)
            d.line((x+14,150,x+48,150),fill=black,width=6)
            d.line((x+14,205,x+48,205),fill=black,width=6)
        d.rounded_rectangle((80,134,240,166),12,fill=white,outline=black,width=8)
        d.ellipse((105,96,215,206),fill=white,outline=black,width=9)
        d.ellipse((131,122,189,180),fill=grey,outline=black,width=7)
        d.ellipse((143,139,151,147),fill=black);d.ellipse((168,139,176,147),fill=black)
        d.arc((146,144,176,170),20,160,fill=black,width=5)
    elif kind==2:  # small ring-shaped orbital habitat
        d.ellipse((22,83,298,228),fill=white,outline=black,width=9)
        d.ellipse((71,114,249,197),fill=grey,outline=black,width=8)
        for x,y in [(47,131),(92,99),(218,99),(265,131),(92,208),(218,208)]:
            d.ellipse((x-8,y-8,x+8,y+8),fill=black)
        d.rounded_rectangle((132,40,188,242),20,fill=white,outline=black,width=9)
        d.ellipse((143,65,177,99),fill=grey,outline=black,width=5)
        d.line((160,40,160,17),fill=black,width=8);d.ellipse((154,6,166,19),fill=white,outline=black,width=4)
    else:  # bulb-nose pocket shuttle
        d.polygon([(124,156),(43,231),(124,220),(146,173)],fill=white,outline=black,width=8)
        d.polygon([(196,156),(277,231),(196,220),(174,173)],fill=white,outline=black,width=8)
        d.ellipse((110,47,210,213),fill=white,outline=black,width=9)
        d.ellipse((124,77,196,149),fill=grey,outline=black,width=8)
        d.ellipse((145,103,153,111),fill=black);d.ellipse((169,103,177,111),fill=black)
        d.arc((150,111,174,132),10,170,fill=black,width=5)
        d.rounded_rectangle((139,206,181,249),9,fill=white,outline=black,width=8)
        d.polygon([(149,248),(160,281),(171,248)], fill=white,outline=black,width=6)
    img=img.crop(img.getbbox())
    img.thumbnail((size,size),Image.Resampling.LANCZOS)
    return img


@lru_cache(maxsize=64)
def font(size, bold=False):
    path = FONT_PATH if bold else FONT_PATH.with_name("DejaVuSans.ttf")
    return ImageFont.truetype(str(path), size)


def num(n):
    return f"{n:,}".replace(",", " ")


def clean(value, limit=100):
    # Prevent control/bidi injection and collapse line breaks from Discord labels.
    return " ".join("".join(c for c in unicodedata.normalize("NFKC", str(value))
                            if unicodedata.category(c) not in {"Cc", "Cf"}).split())[:limit]


def emoji_label(value):
    match = CUSTOM_EMOJI.fullmatch(value)
    if match:
        return ":" + match.group(1) + ":"
    # Render common emoji as Hungarian labels; otherwise use Unicode names rather
    # than missing-glyph boxes in the bundled font.
    common = {"😂":"nevetős", "❤️":"szív", "❤":"szív", "🔥":"tűz", "👍":"like",
              "🐈":"macska", "🎄":"karácsonyfa", "💀":"koponya", "😭":"sírás", "🤣":"röhögés"}
    if value in common:
        return common[value]
    return " · ".join(unicodedata.name(c, "EMOJI").lower().replace("_", " ")
                      for c in value if c not in "\uFE0F\u200D") or "emoji"


class Card:
    def __init__(self, number, title, year, scope, total=10, footer=None):
        self.number = number
        self.accent = PALETTES[(number - 1) % len(PALETTES)]
        self.image = space_background(number)
        self.d = ImageDraw.Draw(self.image)
        # Original clean chapter layout, with a single monochrome doodle
        # floating in the top-right rather than bars, borders or logos.
        doodle=spacecraft_doodle((number-1)%4,140)
        self.image.paste(doodle,(884+(140-doodle.width)//2,32+(140-doodle.height)//2),doodle)
        self.d.rounded_rectangle((56,56,350,112),radius=27,fill=self.accent)
        self.text(78,66,f"WRAPPED / {year}",27,True,BG,248)
        self.text(56,138,title,59,True,INK,814)
        self.text(60,225,"SZERVER WRAPPED",24,True,self.accent)
        self.d.line((56,280,1024,280), fill="#494E68", width=2)
        self.d.line((56,1250,1024,1250), fill="#494E68", width=2)
        self.text(900,1264,f"{number:02}/{total:02}",30,True,self.accent,124)

    def text(self,x,y,value,size=34,bold=False,color=INK,width=968):
        value=clean(value)
        f=font(size,bold)
        while size>16 and self.d.textlength(value,font=f)>width:
            size-=1; f=font(size,bold)
        if self.d.textlength(value,font=f)>width:
            while value and self.d.textlength(value+"…",font=f)>width:
                value=value[:-1]
            value+="…"
        self.d.text((x,y),value,font=f,fill=color)

    def excerpt(self,x,y,value,width=920,lines=2,size=25):
        """Wrap at measured width and stop with an ellipsis, not a tiny font."""
        value=clean(value,350)
        f=font(size)
        rest=value
        for line in range(lines):
            if not rest:
                break
            if self.d.textlength(rest,font=f)<=width:
                part,rest=rest,""
            elif line==lines-1:
                part=rest
                while part and self.d.textlength(part+"…",font=f)>width:
                    part=part[:-1]
                part,rest=part.rstrip()+"…",""
            else:
                end=1
                while end<len(rest) and self.d.textlength(rest[:end+1],font=f)<=width:
                    end+=1
                split=rest.rfind(" ",0,end+1)
                if split>0:
                    end=split
                part,rest=rest[:end],rest[end:].lstrip()
            self.d.text((x,y+line*(size+5)),part,font=f,fill=INK)

    def box(self,x,y,w,h,fill=PANEL):
        self.d.rounded_rectangle((x,y,x+w,y+h),24,fill=fill)

    def stat(self,x,y,w,h,label,value,fill=PANEL):
        self.box(x,y,w,h,fill)
        self.text(x+24,y+18,label,25,True,MUTED,w-48)
        self.text(x+24,y+56,value,64,True,self.accent,w-48)

    def rows(self, rows, y=320, step=108, max_rows=5):
        rows=list(rows)[:max_rows]
        if not rows:
            self.text(60,y,"Nincs adat.",38,True,MUTED)
            return
        max_value=max((r[2] for r in rows),default=1) or 1
        for i,(label,value,magnitude) in enumerate(rows):
            pos=y+i*step
            self.box(56,pos,968,step-12)
            self.text(78,pos+10,label,33,True,INK,588)
            self.text(680,pos+10,value,33,True,self.accent,320)
            self.d.rounded_rectangle((80,pos+56,1000,pos+68),6,fill="#28435B")
            end=80+round(920*max(0,magnitude)/max_value)
            if end>80:
                self.d.rounded_rectangle((80,pos+56,end,pos+68),6,fill=self.accent)

    def section(self,y,label):
        self.text(58,y,label,27,True,self.accent)

    def png(self):
        result=BytesIO()
        self.image.save(result,"PNG",compress_level=4)
        result.seek(0)
        return result


def wrapped_scope_label(stats,channel_count,checkpoint_cutoff=None,sample=False):
    scope=f"{channel_count} csatorna/szál • budapesti idő szerint"
    if stats.end < datetime(stats.year+1,1,1,tzinfo=BUDAPEST):
        scope+=f" • {stats.end:%m.%d. %H:%M}-ig"
    if checkpoint_cutoff is not None:
        scope+=f" • előre összesítve: {checkpoint_cutoff:%m.%d. %H:%M}-ig"
    if sample:
        scope="MINTAADATOK • "+scope
    return scope


def render_hall_card(year,scope,channels,hits,previews,frames,checkpoint_cutoff=None,authors=None):
    """Five photo-friendly tiles: the winner spans the full width."""
    c=Card(3,"Hall of Fame",year,scope)
    c.section(310,"AZ ÉV ÖT LEGNÉPSZERŰBB ÜZENETE")
    if not hits:
        c.text(60,360,"Nincs adat.",38,True,MUTED)
    for i,(n,mid,cid) in enumerate(hits):
        if i==0:
            x,y,w,h=56,350,968,302
        else:
            x,y,w,h=56+(i-1)%2*492,666+(i-1)//2*280,476,266
        c.box(x,y,w,h)
        c.text(x+16,y+11,f"H{i+1} · #{channels.get(cid,f'csatorna {cid}')}",28,True,INK,w-32)
        c.text(x+16,y+48,f"{num(n)} reakció",25,True,c.accent,150)
        if authors and mid in authors:
            c.text(x+175,y+48,authors[mid],25,True,INK,w-191)
        # Keep the entire image visible; no automatic cropping.
        frame=frames.get(mid)
        preview=previews.get(mid,"[Nincs előnézet]")
        if frame is not None:
            has_text=bool(preview and not preview.startswith("["))
            if i==0:
                img_w=450 if has_text else w-32
                frame=ImageOps.contain(frame,(img_w,205),Image.Resampling.LANCZOS)
                c.image.paste(frame,(x+16+(img_w-frame.width)//2,y+84+(205-frame.height)//2))
                if has_text:
                    c.excerpt(x+490,y+91,preview,width=450,lines=6,size=24)
            else:
                img_w,img_h=w-32,148 if has_text else 170
                frame=ImageOps.contain(frame,(img_w,img_h),Image.Resampling.LANCZOS)
                c.image.paste(frame,(x+16+(img_w-frame.width)//2,y+82+(img_h-frame.height)//2))
                if has_text:
                    c.excerpt(x+16,y+235,preview,width=w-32,lines=1,size=19)
        else:
            c.excerpt(x+16,y+91,preview,width=w-32,lines=6 if i==0 else 5,size=27 if i==0 else 23)
    c.text(56,1220,"H1–H5: eredeti üzenetek • reakciószám: beolvasáskori állapot",20,False,MUTED)
    return c


def hall_page_groups(entries):
    """The winner has a dedicated card; places 2–5 share equal grid tiles."""
    ranked_entries=list(enumerate((entries or [])[:5],1))
    return ([ranked_entries[:1],ranked_entries[1:]]
            if len(ranked_entries)>1 else [ranked_entries])


def centered_excerpt(card,x,y,width,height,value,size=36):
    """Measured line wrapping, bounded output and true two-axis centering."""
    rest=clean(value,350)
    if not rest or width<=0 or height<=0:
        return
    f=font(size)
    step=size+8
    max_lines=max(1,height//step)
    lines=[]
    while rest and len(lines)<max_lines:
        if card.d.textlength(rest,font=f)<=width:
            lines.append(rest)
            break
        end=1
        while end<len(rest) and card.d.textlength(rest[:end+1],font=f)<=width:
            end+=1
        if len(lines)==max_lines-1:
            part=rest[:end].rstrip()
            while part and card.d.textlength(part+"…",font=f)>width:
                part=part[:-1].rstrip()
            lines.append(part+"…")
            break
        split=rest.rfind(" ",0,end+1)
        if split>0:
            end=split
        lines.append(rest[:end].strip())
        rest=rest[end:].lstrip()
    bounds=[card.d.textbbox((0,i*step),line,font=f) for i,line in enumerate(lines)]
    top=min(box[1] for box in bounds)
    bottom=max(box[3] for box in bounds)
    base_y=y+(height-(bottom-top))/2-top
    for i,(line,box) in enumerate(zip(lines,bounds)):
        left=x+(width-(box[2]-box[0]))/2-box[0]
        card.d.text((round(left),round(base_y+i*step)),line,font=f,fill=INK)


def render_hall_pages(year,scope,channels,entries,start_page=3,total=None):
    """Approved two-card layout, keeping images whole and names understated."""
    groups=hall_page_groups(entries)
    total=total if total is not None else 9+len(groups)
    pages=[]
    for offset,group in enumerate(groups):
        c=Card(start_page+offset,"Hall of Fame",year,scope,total=total)
        c.section(310,"AZ ÉV LEGNÉPSZERŰBB ÜZENETE" if offset==0 else
                  f"A 2–{group[-1][0]}. LEGNÉPSZERŰBB ÜZENET" if len(group)>1 else "A 2. LEGNÉPSZERŰBB ÜZENET")
        if not group:
            c.text(60,360,"Nincs adat.",38,True,MUTED)
        for i,(rank,entry) in enumerate(group):
            spotlight=offset==0
            x,y,w,h=(56,350,968,864) if spotlight else (56+i%2*492,350+i//2*438,476,426)
            c.box(x,y,w,h)
            label=channels.get(entry.channel_id,f"csatorna {entry.channel_id}")
            reaction_w=250 if spotlight else 152
            c.text(x+18,y+12,f"H{rank} · #{label}",29 if spotlight else 24,True,INK,w-reaction_w-48)
            c.text(x+w-reaction_w-25,y+13,f"{num(entry.count)} reakció",26 if spotlight else 22,True,c.accent,reaction_w)
            # Actual top five per-message reactions, without individual counts.
            # Unavailable emoji assets are skipped rather than substituting a
            # different custom emoji which happened to have the same name.
            icons=[frame for _,frame in entry.reaction_icons[:5] if frame is not None]
            name_w=w-reaction_w-48 if icons else w-36
            c.text(x+18,y+49,entry.author_name,22 if spotlight else 21,False,MUTED,name_w)
            icon_size=24 if spotlight else 21
            icon_x=x+w-reaction_w-25
            for j,frame in enumerate(icons):
                thumb=ImageOps.contain(frame.convert("RGBA"),(icon_size,icon_size),Image.Resampling.LANCZOS)
                c.image.paste(thumb,(icon_x+j*(icon_size+5)+(icon_size-thumb.width)//2,
                    y+47+(icon_size-thumb.height)//2),thumb)
            text_w=w-36
            if entry.frame is not None:
                has_text=bool(entry.excerpt and not entry.excerpt.startswith("["))
                caption_h=(125 if spotlight else 88) if has_text else 0
                area_w,area_h=text_w,h-84-18-caption_h
                frame=ImageOps.contain(entry.frame.convert("RGB"),(area_w,area_h),Image.Resampling.LANCZOS)
                c.image.paste(frame,(x+18+(area_w-frame.width)//2,y+81+(area_h-frame.height)//2))
                if has_text:
                    centered_excerpt(c,x+18,y+h-caption_h-6,text_w,caption_h-8,entry.excerpt,
                                      size=32 if spotlight else 26)
            else:
                centered_excerpt(c,x+18,y+84,text_w,h-102,entry.excerpt,
                                  size=46 if spotlight else 40 if len(entry.excerpt)<14 else 36)
        pages.append(c)
    return pages


def render_cards(stats, guild_id, channel_count, channels, authors, checkpoint_cutoff=None, sample=False, gif_frames=None, hall_previews=None, asset_frames=None, hall_entries=None, expanded_hall=False):
    """IDs resolved on the event loop; rendering itself is CPU-only."""
    year=stats.year
    scope=wrapped_scope_label(stats,channel_count,checkpoint_cutoff,sample)
    channel=lambda cid: "#"+channels.get(cid,f"csatorna {cid}")
    author=lambda uid: "@"+authors.get(uid,f"tag {uid}")
    cards=[]
    total=9+len(hall_page_groups(hall_entries)) if expanded_hall else 10
    def new(title):
        c=Card(len(cards)+1,title,year,scope,total=total)
        cards.append(c)
        return c

    c=new("Az év számokban")
    c.box(56,320,968,336,c.accent)
    sticker=spacecraft_doodle(2,180)
    c.image.paste(sticker,(805,435),sticker)
    c.text(88,354,"ELKÜLDÖTT ÜZENET",30,True,BG)
    c.text(80,400,num(stats.messages),154,True,BG,700)
    c.text(88,580,"Ennyi üzenetet küldtetek idén.",30,True,BG,900)
    metrics=[("Leírt szó",stats.total_words),("Aktív tag",len(stats.authors)),
             ("Feltöltött kép",stats.images),("Megosztott link",stats.links)]
    for i,(label,n) in enumerate(metrics):
        c.stat(56+(i%2)*492,680+(i//2)*236,476,214,label,num(n))

    c=new("A szerver szókincse")
    # Fit complete words inside the panel rather than clipping the standalone
    # edge-to-edge wordcloud. Deterministic spiral placement, largest words first.
    c.box(56,302,968,500,"#0C2234")
    entries=ranked(stats.words,70)
    occupied=[]
    if entries:
        max_n=entries[0][1]
        colors=(c.accent,"#B5D9F1","#E6CEFF","#8FE8E2","#BBCDFF",INK)
        for i,(word,n) in enumerate(entries):
            size=round(22+95*(n/max_n)**.55)
            placed=False
            for scale in (1,.83,.68,.54,.42):
                f=font(max(18,round(size*scale)),True)
                left,top,right,bottom=c.d.textbbox((0,0),word,font=f)
                w,h=right-left,bottom-top
                for j in range(900):
                    angle=j*.72 + i*.98
                    radius=3.0*math.sqrt(j)
                    # Elliptical spiral covers the whole panel.
                    x=round(540 + radius*math.cos(angle)*5.5 - w/2)
                    y=round(552 + radius*math.sin(angle)*2.65 - h/2)
                    if x<74 or y<318 or x+w>1006 or y+h>785:
                        continue
                    if any(x+w+7>xx and x<xx+ww+7 and y+h+7>yy and y<yy+hh+7
                           for xx,yy,ww,hh in occupied):
                        continue
                    c.d.text((x-left,y-top),word,font=f,fill=colors[i%len(colors)])
                    occupied.append((x,y,w,h))
                    placed=True
                    break
                if placed:break
    else:
        c.text(75,340,"Nincs szófelhőhöz elegendő adat.",36,True)
    c.section(830,"AZ 5 LEGGYAKORIBB SZÓ")
    c.section(1000,f"{year-1}-HÖZ KÉPEST GYAKORIBB SZAVAK (10 000 SZÓRA VETÍTVE)")
    for i,(word,n) in enumerate(ranked(stats.words)):
        c.text(58+(i%3)*326,873+(i//3)*53,f"{word}  {num(n)}",29,True,INK,312)
    for i,(word,increase,_) in enumerate(stats.trends()):
        c.text(58+(i%3)*326,1045+(i//3)*53,f"{word}  +{increase:.0f}",29,True,INK,312)
    if not stats.trends(): c.text(60,1048,"Nincs elég összehasonlítható adat.",30,False,MUTED)

    hits=stats.reaction_hall() if hall_entries is None else [entry.hit for entry in hall_entries]
    previews=(hall_previews or {}) if hall_entries is None else {entry.message_id:entry.excerpt for entry in hall_entries}
    frames={} if hall_entries is None else {entry.message_id:entry.frame for entry in hall_entries}
    if expanded_hall:
        cards.extend(render_hall_pages(year,scope,channels,hall_entries,len(cards)+1,total))
    else:
        cards.append(render_hall_card(year,scope,channels,hits,previews,frames,checkpoint_cutoff,
                                      {entry.message_id:entry.author_name for entry in hall_entries or []}))

    c=new("A legkaotikusabb nap")
    busy=stats.busiest_day()
    if busy:
        c.box(56,320,968,560,c.accent)
        sticker=spacecraft_doodle(0,200)
        c.image.paste(sticker,(780,560),sticker)
        c.text(86,365,f"{busy[0]:%Y.%m.%d.}",86,True,BG,900)
        c.text(82,490,num(busy[1]),171,True,BG,690)
        c.text(86,690,"ÜZENET EGYETLEN NAPON",38,True,BG,680)
        c.stat(56,915,968,215,"Legpörgősebb csatorna",channel(busy[2]))
        c.text(56,1160,"D1: az aznapi beszélgetés első üzenete.",28,False,MUTED)
    else:c.text(56,330,"Nincs adat.",40,True,MUTED)

    c=new("Az év mémjei")
    groups=[("LEGGYAKORIBB EMOJIK","emoji",emoji_rankings(stats.emojis),emoji_label),
            ("REAKCIÓK","reaction",emoji_rankings(stats.reaction_emojis),emoji_label),
            ("MATRICÁK","sticker",sticker_rankings(stats),str)]
    asset_frames = asset_frames or {}
    for i,(title,group,entries,label) in enumerate(groups):
        y=310+i*168
        c.section(y,title)
        if not entries:c.text(58,y+45,"Nincs adat.",30,False,MUTED)
        for j,(key,n,_) in enumerate(entries):
            x=56+j*328
            c.box(x,y+37,312,121)
            frame=asset_frames.get((group,key))
            if frame is not None:
                frame=ImageOps.contain(frame.convert("RGBA"),(94,94),Image.Resampling.LANCZOS)
                c.image.paste(frame,(x+13+(94-frame.width)//2,y+50+(94-frame.height)//2),frame)
                c.text(x+118,y+76,"×"+num(n),43,True,c.accent,182)
            else:
                c.text(x+14,y+45,label(key),25,True,INK,286)
                c.text(x+14,y+78,"×"+num(n),43,True,c.accent,286)
    c.section(830,"LEGTÖBBSZÖR MEGOSZTOTT GIF-EK")
    gifs=[(key,n) for key,n in ranked(stats.gifs,3) if n>1]
    gif_frames=gif_frames or {}
    if not gifs:c.text(56,886,"Nincs többször megosztott GIF.",30,False,MUTED)
    for i,(key,n) in enumerate(gifs):
        x=56+i*328
        c.box(x,875,312,300)
        frame=gif_frames.get(key)
        if frame is not None:
            frame=ImageOps.contain(frame,(286,211),Image.Resampling.LANCZOS)
            c.image.paste(frame,(x+13+(286-frame.width)//2,888+(211-frame.height)//2))
        else:
            c.text(x+13,970,"Nincs előnézet",25,True,MUTED,286)
        c.text(x+15,1115,f"G{i+1}  •  {num(n)}×",37,True,c.accent,282)
    c.text(56,1201,"G1–G3: az eredeti animációk linkjei • az emojik száma becslés." if gifs else "Az emojik száma becslés.",22,False,MUTED)

    c=new("Csatornarangsor")
    c.section(308,"ÜZENETSZÁM / ARÁNY / AKTÍV TAGOK")
    c.rows([(channel(cid),f"{num(n)} · {n/stats.messages:.1%} · {len(stats.channel_members[cid])} tag".replace(".",","),n)
            for cid,n in ranked(stats.channels)],350,112)
    c.section(945,"AHOL A LEGTÖBBEN ÍRTAK")
    c.rows([(channel(cid),f"{num(n)} tag",n) for cid,n in ranked(
          {cid:len(members) for cid,members in stats.channel_members.items()},3)],985,82,3)

    c=new("A szerver sosem alszik")
    peak=ranked(stats.hours,1)
    if peak:
        (day,hour),n=peak[0]
        c.stat(56,320,968,210,"Legpörgősebb óra",f"{DAYS[day]} {hour:02}:00–{hour:02}:59")
        c.text(60,550,f"{num(n)} üzenet az évben",38,True,c.accent)
    c.section(642,"MIKOR PÖRGÖTT A CHAT?")
    # A full-width heatmap in the same visual language as the rest of the cards.
    c.box(56,690,968,460)
    top=max(stats.hours.values(),default=0)
    x0,y0,cellx,celly=136,755,35,48
    for hour in range(24):
        c.text(x0+hour*cellx,y0-31,f"{hour:02}",18,False,MUTED,32)
    for day in range(7):
        c.text(71,y0+day*celly+7,DAYS[day],24,True,INK,58)
        for hour in range(24):
            n=stats.hours[day,hour]
            weight=(n/top)**.55 if top else 0
            color=tuple(round(a+(b-a)*weight) for a,b in zip((13,32,49),(169,233,255)))
            x=x0+hour*cellx;y=y0+day*celly
            c.d.rounded_rectangle((x,y,x+30,y+39),6,fill=color)
    c.text(72,1100,f"0 → {num(top)} üzenet",25,True,c.accent)
    c.text(56,1174,"Budapesti idő szerint • az év összes üzenete",28,False,MUTED)

    c=new("Hónapról hónapra")
    c.section(310,"HAVONTA A KÉT LEGGYAKORIBB KULCSSZÓ")
    for m in range(1,13):
        x=56+((m-1)%2)*492; y=350+((m-1)//2)*108
        words=", ".join(w for w,_ in ranked(stats.month_words.get(m,{}),2)) or "–"
        c.box(x,y,476,98)
        c.text(x+16,y+6,MONTHS[m-1].upper(),23,True,c.accent)
        c.text(x+16,y+43,words,30,True,INK,442)
    c.section(1010,"VISSZATÉRŐ KIFEJEZÉSEK")
    phrases=[(p,n) for p,n in ranked(stats.phrases,3) if n>=3]
    for i,(p,n) in enumerate(phrases):
        c.text(56,1054+i*43,f"{p}  ×{num(n)}",28,True,INK)
    if not phrases:c.text(56,1054,"Nincs adat.",28,False,MUTED)
    if stats.phrases_truncated:c.text(56,1190,"A kifejezések számlálását korlátozza a memória.",22,False,MUTED)

    c=new("A szerver szószátyárai")
    c.section(310,"AKIK A LEGTÖBBET ÍRTAK")
    c.rows([(author(uid),f"{num(n)} üzenet",n) for uid,n in ranked({uid:n for uid,n in stats.authors.items() if uid in authors},3)],350,112,3)
    avg=ranked({uid:stats.author_words[uid]/count for uid,count in stats.authors.items() if count>=10 and uid in authors},1)
    reaction=ranked({uid:n for uid,n in stats.reactions_received.items() if n and uid in authors},1)
    replies=ranked({uid:n for uid,n in stats.replies_received().items() if uid in authors},1)
    for i,(label,rows,fmt) in enumerate([
        ("Leghosszabb üzenetek átlagosan (legalább 10 üzenet)",avg,lambda v:f"{v:.1f} szó".replace(".",",")),
        ("Aki a legtöbb reakciót kapta",reaction,lambda v:num(v)),
        ("Aki a legtöbb választ kapta",replies,lambda v:num(v))]):
        y=712+i*164
        c.box(56,y,968,148)
        c.text(78,y+12,label,27,True,MUTED)
        if rows:
            uid,n=rows[0]
            c.text(78,y+60,author(uid),46,True,INK,640)
            c.text(750,y+65,fmt(n),42,True,c.accent,246)
        else:c.text(78,y+60,"Nincs adat.",36,False,MUTED)

    c=new("Az év alakulása")
    def change(n,prev):return f"{(n-prev)/prev:+.1%}".replace(".",",") if prev else "–"
    c.stat(56,305,476,174,"Üzenetek számának változása",change(stats.messages,stats.previous_messages))
    c.stat(548,305,476,174,"Aktív tagok számának változása",change(len(stats.authors),len(stats.previous_authors)))
    c.text(56,493,f"{year-1}: {num(stats.previous_messages)} üzenet • {len(stats.previous_authors)} aktív tag",29,True,INK)
    peak=ranked(stats.month_messages,1)
    c.text(56,535,f"A legpörgősebb hónap: {MONTHS[peak[0][0]-1] if peak else '–'}",28,True,c.accent)
    partial=stats.end < datetime(year+1,1,1,tzinfo=BUDAPEST)
    c.text(56,580,f"{year}: {stats.end:%m.%d.}-ig • {year-1}: teljes év" if partial else f"Két teljes naptári év összehasonlítása",26,False,MUTED)
    chart_bounds=(46,618,1034,1216)
    patch=c.image.crop(chart_bounds)
    patch=Image.blend(patch,Image.new("RGB",patch.size,BG),.55)
    c.image.paste(patch,chart_bounds[:2])
    c.section(630,f"HAVI ÜZENETSZÁM ÉS AKTÍV TAGOK  •  {year} / {year-1}")
    peak=max([*stats.month_messages.values(),*stats.previous_month_messages.values(),1])
    for m in range(1,13):
        y=674+(m-1)*45
        n=stats.month_messages[m]; p=stats.previous_month_messages[m]
        elapsed=datetime(year,m,1,tzinfo=BUDAPEST)<stats.end
        c.text(56,y,MONTHS[m-1],24,True,INK,108)
        if n: c.d.rounded_rectangle((174,y+6,174+max(2,round(n/peak*335)),y+15),4,fill=c.accent)
        if p: c.d.rounded_rectangle((174,y+21,174+max(2,round(p/peak*335)),y+30),4,fill=MUTED)
        c.text(530,y,f"{num(n)} / {len(stats.month_members[m])} tag" if elapsed else "–",23,True,INK,250)
        c.text(808,y,f"tavaly {num(p)}",23,False,MUTED,214)
    if partial:
        c.text(56,1220,"Az idei adatok még nem fedik le a teljes évet.",20,False,MUTED)
    return [card.png() for card in cards]
