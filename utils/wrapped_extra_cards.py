"""Private opt-in companion cards, rendered in the same space-opera style."""
from datetime import datetime
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps, ImageDraw

from utils.wrapped import MONTHS, ranked
from utils.wrapped_cards import Card, BG, INK, MUTED, num, spacecraft_doodle
from utils.wrapped_extras import trip_dates, trip_summary
from utils.wordcloud import BUDAPEST


def decode_screenshot(data):
    """Bound the decoded size; never animate, preserve pixels, discard metadata."""
    with Image.open(BytesIO(data), formats=["PNG","JPEG","WEBP"]) as img:
        if img.width*img.height > 20_000_000 or getattr(img,"is_animated",False):
            raise ValueError("Unsupported screenshot")
        return ImageOps.exif_transpose(img).convert("RGB")


ART_ROOT=Path("usr/wrapped_game_art")
FULL_MONTHS=("január","február","március","április","május","június",
             "július","augusztus","szeptember","október","november","december")


def load_game_art(name, size, root=None):
    """Only operator-provided images; no runtime network calls."""
    if not name or Path(name).name!=name:
        return None
    root=(ART_ROOT if root is None else Path(root)).resolve()
    path=root/name
    try:
        if path.resolve().parent!=root or path.stat().st_size>8*1024*1024:
            return None
        with Image.open(path,formats=["PNG","JPEG","WEBP"]) as img:
            if img.width*img.height>20_000_000 or getattr(img,"is_animated",False):
                return None
            return ImageOps.fit(ImageOps.exif_transpose(img).convert("RGB"),size,Image.Resampling.LANCZOS)
    except (OSError,ValueError,Image.DecompressionBombError):
        return None


def game_tile(c,x,y,month,titles,art_names,root=None):
    w,h=476,145
    tile=Image.new("RGB",(w,h),"#0B1E31")
    titles=titles or ["–"]
    parts=len(titles)
    for i,title in enumerate(titles):
        left=round(i*w/parts);right=round((i+1)*w/parts)
        name=art_names[i] if i<len(art_names) else None
        art=load_game_art(name,(right-left,h),root)
        if art is not None:
            # Visible game art, a smooth dark lower edge behind the title.
            overlay=Image.new("RGBA",art.size)
            d=ImageDraw.Draw(overlay)
            for py in range(h):
                alpha=round(34+184*max(0,(py/h-.30)/.70))
                d.line((0,py,art.width,py),fill=(5,13,25,alpha))
            tile.paste(Image.alpha_composite(art.convert("RGBA"),overlay).convert("RGB"),(left,0))
    draw=ImageDraw.Draw(tile)
    if parts==2:
        draw.line((w//2,0,w//2,h),fill="#071421",width=3)
    mask=Image.new("L",(w,h),0)
    ImageDraw.Draw(mask).rounded_rectangle((0,0,w-1,h-1),20,fill=255)
    c.image.paste(tile,(x,y),mask)
    c.d.rounded_rectangle((x+10,y+8,x+160,y+38),12,fill="#0B1E31")
    c.text(x+20,y+9,month.upper(),21,True,c.accent,140)
    for i,title in enumerate(titles):
        left=round(i*w/parts)
        c.text(x+left+13,y+104,title,29 if parts==1 else 25,True,INK,round(w/parts)-26)


def render_extra_cards(config, now, voice, creators, chat_days, names, members, screenshots, cutoff=None, sample=False):
    """Return filename / PNG / alt bundles; no external data/services."""
    year=config["year"]
    results=[]
    specs=[]
    if config.get("games"):
        specs.append(("games","Az év játékai"))
    if voice is not None:
        specs += [("voice-channels","A legpörgősebb hangcsatornák"),("voice-members","A hangcsatornák törzsvendégei")]
    if config.get("trip"):
        specs.append(("trip",config["trip"].get("title","A nagy utazás")))
    if creators is not None:
        specs.append(("sources","A legnépszerűbb alkotók"))
    if screenshots:
        specs.append(("screenshots",config.get("screenshot_title","Hall of Shame")))
    for number,(key,title) in enumerate(specs,1):
        traffic=("MINTAADATOK" if sample else "") if key=="games" else ("MINTAADATOK • " if sample else "")+"Budapesti idő szerint"
        if cutoff is not None and key in {"voice-channels","voice-members","trip","sources"}:
            traffic+=f" • előre összesítve: {cutoff:%m.%d. %H:%M}-ig"
        c=Card(number,title,year,traffic,total=len(specs),footer=("Játékképek: hivatalos kiadói anyagok • űrfotó: NASA/JPL" if key=="games" and config.get("game_art") else "Űrfotók: NASA/JPL"))
        alt=title
        if key=="games":
            for m in range(1,13):
                x=56+(m-1)%2*492; y=305+(m-1)//2*154
                titles=config["games"].get(str(m),[])
                game_tile(c,x,y,FULL_MONTHS[m-1],titles,config.get("game_art",{}).get(str(m),[]))
            alt += ": "+ "; ".join(f"{FULL_MONTHS[m-1]}: {', '.join(config['games'].get(str(m),[])) or '–'}" for m in range(1,13))
        elif key=="voice-channels":
            c.box(56,320,968,238,c.accent)
            c.text(86,350,"ÖSSZES BELÉPÉS A HANGCSATORNÁKRA",28,True,BG)
            c.text(84,408,num(sum(voice.channels.values())),100,True,BG,900)
            c.section(590,"AZ ÖT LEGGYAKRABBAN HASZNÁLT HANGCSATORNA")
            rows=ranked(voice.channels,5)
            c.rows([(names.get(cid,"Törölt / nem elérhető hangcsatorna"),num(n),n) for cid,n in rows],635,110)
            c.text(56,1200,"Az AFK-csatorna nélkül • belépések száma, nem eltöltött idő",24,False,MUTED)
            alt += ": "+ str(sum(voice.channels.values()))+" csatlakozás; "+", ".join(f"{names.get(cid,'Törölt / nem elérhető hangcsatorna')}: {n}" for cid,n in rows)
        elif key=="voice-members":
            c.section(310,"AKIK A LEGTÖBB NAPON BELÉPTEK")
            rows=voice.top_members(members)
            maximum=rows[0][1] if rows else 1
            if not rows:c.text(56,370,"Nincs értékelhető adat.",32,True,MUTED)
            for i,(uid,n) in enumerate(rows):
                y=350+i*82
                c.box(56,y,968,72)
                c.text(75,y+15,f"{i+1:02}.",28,True,c.accent,62)
                c.text(145,y+12,members[uid],34,True,INK,590)
                c.text(785,y+12,f"{n} nap",31,True,c.accent,212)
                c.d.rounded_rectangle((145,y+58,145+max(2,round(590*n/maximum)),y+62),2,fill=c.accent)
            c.text(56,1200,"Minden nap csak egyszer számít, az AFK-csatorna pedig nem.",24,False,MUTED)
            alt += ": "+", ".join(f"{members[uid]}: {n} nap" for uid,n in rows)
        elif key=="trip":
            trip=config["trip"]
            first,start,end,last=trip_dates(trip)
            alt+=f": {start:%m.%d.}–{end:%m.%d.}, {trip['travelers']} fő"
            c.box(56,310,968,190,c.accent)
            c.text(84,332,f"{start:%m.%d.} – {end:%m.%d.}",60,True,BG,730)
            c.text(84,407,f"{trip['travelers']} UTAZÓ • KÖZÖS KÜLDETÉS",35,True,BG,720)
            doodle=spacecraft_doodle(3,126)
            c.image.paste(doodle,(862,340),doodle)
            for i,(label,counts) in enumerate([("ÜZENETEK A SZERVEREN",chat_days),("BELÉPÉSEK A HANGCSATORNÁKRA",voice.days if voice else None)]):
                y=526+i*331
                c.section(y,label)
                if counts is None:
                    c.text(56,y+55,"Nincs adat a hangcsatornákról.",30,True,MUTED)
                    continue
                days,avg,change=trip_summary(counts,trip,now)
                if not days:
                    c.text(56,y+55,"Még nincs elég adat.",30,True,MUTED)
                    continue
                width=30; x=70; top=y+50; bottom=y+216
                scale=max([counts[d] for d in days]+[1])
                c.box(56,top-5,968,180)
                # The tinted region covers the entire travel window incl zero days.
                l=x+(start-first).days*width
                r=x+(end-first).days*width+27
                c.d.rectangle((l,top,r,bottom),fill="#294252")
                for day in days:
                    xx=x+(day-first).days*width
                    n=counts[day]
                    if n:
                        h=max(2,round(150*n/scale))
                        c.d.rounded_rectangle((xx,bottom-h,xx+22,bottom),4,fill=c.accent if start<=day<=end else MUTED)
                    if day.day in {1,8,15,23,31}:
                        c.text(xx,bottom+4,str(day.day),16,False,MUTED,29)
                values=[f"{a:.1f}".replace(".",",") if a is not None else "–" for a in avg]
                c.text(56,y+251,f"Napi átlag: előtte {values[0]}  ·  közben {values[1]}  ·  utána {values[2]}",28,True,INK)
                delta=f"{change:+.1%}".replace(".",",") if change is not None else "–"
                c.text(56,y+289,f"Változás az utazás előtti átlaghoz képest: {delta}",25,True,c.accent)
                alt+=f"; {label}: napi átlagok {', '.join(values)}; változás {delta}"
        elif key=="sources":
            c.section(320,"AZ ÖT LEGTÖBBSZÖR MEGJELÖLT ALKOTÓ")
            rows=creators.top()
            c.rows([(f"{i+1}. {label}",f"{num(n)} poszt",n) for i,(label,n) in enumerate(rows)],370,148)
            c.text(56,1130,f"{sum(creators.counts.values())} egyértelmű forrásmegjelölés",32,True,c.accent)
            c.text(56,1185,f"{creators.skipped} poszt kimaradt, mert nem volt egyértelmű a név.",24,False,MUTED)
            alt += ": "+", ".join(f"{name}: {n}" for name,n in rows)
        else:
            c.section(310,"VÁLOGATÁS AZ ÉV GYÖNGYSZEMEIBŐL")
            count_images=min(4,len(screenshots))
            for i,(data,count) in enumerate(screenshots[:4]):
                if count_images==1:
                    x,y,w,h=56,350,968,840
                elif count_images==2 or count_images==3 and i==0:
                    x,y,w,h=56,350+i*430,968,410
                elif count_images==3:
                    x,y,w,h=56+(i-1)*492,780,476,410
                else:
                    x,y,w,h=56+i%2*492,350+i//2*430,476,410
                c.box(x,y,w,h)
                img=decode_screenshot(data)
                size=(w-32,h-60)
                img=ImageOps.contain(img,size,Image.Resampling.LANCZOS)
                c.image.paste(img,(x+16+(size[0]-img.width)//2,y+12+(size[1]-img.height)//2))
                c.text(x+16,y+h-38,f"{count} reakció",24,True,c.accent,w-32)
            c.text(56,1210,"Válogatás a jóváhagyott képekből.",24,False,MUTED)
            alt += f": {len(screenshots[:4])} jóváhagyott képernyőkép."
        results.append((f"wrapped-extra-{key}.png",c.png(),alt[:1024]))
    return results
