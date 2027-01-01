# ruinBot

> ez csak cirkadián adjusztment nem igazi bruszt tesomsz.

Magyar nyelvű Discord-bot közösségi hülyeségekhez, Markov-láncos szöveggeneráláshoz és néhány tényleg hasznos dologhoz. Python 3.12 és discord.py 2.x.

- [Telepítés](#telepítés)
- [Parancsok](#parancsok)
- [Automatikus funkciók](#automatikus-funkciók)
- [Üzemeltetés és fejlesztés](#üzemeltetés-és-fejlesztés)

## Telepítés

### 1. Discord alkalmazás

1. Hozz létre egy alkalmazást és egy botot a [Discord Developer Portalon](https://discord.com/developers/applications).
2. A **Bot** oldalon kapcsold be mindhárom Privileged Gateway Intentet: Presence, Server Members és Message Content.
3. Hívd meg a botot a szerveredre a `bot` és az `applications.commands` scope-pal.
4. A [main.py](main.py) fájlban állítsd át a `sync_guild` azonosítóját a saját szervered ID-jára. A slash parancsok induláskor erre a szerverre szinkronizálódnak.

**Jogosultságok:** a működéshez a botnak látnia kell a használni kívánt csatornákat, olvasnia az előzményeket, üzenetet és fájlt kell tudnia küldeni, illetve embedet megjeleníteni. Egyes funkciók további jogokat igényelnek:

| Funkció | Szükséges jog |
| --- | --- |
| Linkjavítás | Manage Messages az eredeti embed elrejtéséhez |
| Szerepkörök | Manage Roles; a bot szerepköre legyen a kiosztható szerepkörök fölött |
| Emoji importálása | Create Expressions vagy Manage Expressions a kérőnek és a botnak is |
| Játékmegjelenési események | Manage Events a kérőnek és a botnak is |

### 2. Beállítások

Másold le a [`.env-example`](.env-example) fájlt `.env` néven.

| Változó | Mire való? |
| --- | --- |
| `DISCORD_TOKEN` | A saját Discord-botod tokenje (kötelező). |
| `CHANNEL` | Annak a csatornának az ID-ja, ahová induláskor a bot a „na re” üzenetet küldi (kötelező). |
| `MORNING_HOUR`, `MORNING_MINUTE` | A napi reggeli üzenet ideje UTC-ben; mindkettő kell a reggeli funkcióhoz. |
| `IMGFLIP_USER`, `IMGFLIP_PASS` | Imgflip-fiók a mémgeneráláshoz; opcionális. |
| `SPECIAL_DATE`, `SPECIAL_ADJECTIVE` | Egyedi nap és melléknév a reggeli üzenethez; opcionális. |
| `BOT_FRIENDS` | Azon botok ID-jai, amelyek megszólíthatják a ruinBotot; vesszővel elválasztva. |

A reggeli üzenet példabeli UTC 07:00 időpontja Budapesten télen 08:00, nyáron 09:00.

A további, szerverfüggő integrációk opcionális beállításait az érintett cogokban találod (`CZ`, `CZ_SERV`, `KOZEL_*`, `MUSICBOT_*`, `VOCARD_IDS`). Tokent és jelszót ne commitolj.

### 3. Indítás

A repó gyökérkönyvtárából, Python 3.12-vel (lehetőleg virtuális környezetben):

~~~bash
python -m venv .venv
~~~

Aktiválás Linux/macOS rendszeren: `source .venv/bin/activate`; Windowson PowerShellben: `.\.venv\Scripts\Activate.ps1`.

~~~bash
python -m pip install -r requirements.txt
mkdir usr
python main.py
~~~

Ha az `usr/` már létezik, nem kell újra létrehozni. A bot automatikusan betölti a cogokat, és létrehozza a szükséges adatfájlokat.

## Parancsok

A bot prefixe `r!`. A hibrid parancsok slash és prefix formában is használhatók (pl. `/markov` és `r!markov`). A csak slash, illetve a csak prefix parancsokat külön jelöljük.

### Markov, mémek és egyéb hülyeségek

| Parancs | Funkció |
| --- | --- |
| `/markov [seed]` | Véletlen mondat a szerver Markov-korpuszából; opcionális kezdőszöveggel. Prefixes alias: `r!mark`. |
| `/markovpic [seed] [template]` | Imgflip-mém generált felirattal; sablonkeresővel. Slash alias: `/meme`. |
| `/demotivator [user] [image_url]` | Demotivátor készítése. Üzeneten az Apps → Make Demotivator menüpontból is elérhető. |
| `/captcha` | Véletlen CAPTCHA a Markov-szókincsből. |
| `/kifogas` | Véletlen kifogás. |
| `/gork` | Gork megmondja az igazságot. (Valójában véletlenszerű igen/nem kép.) |
| `/cz` | Külön konfigurált szerveren elérhető becenév-generálás. |
| `/ruin` | Brusztolás, avagy a szerencsekerék. |
| `/ruinlb` | A nyertesek ranglistája. |
| `/lastwin` | A legutóbbi nyertes. |
| `/ruintrylb [which]` | Próbálkozási ranglista; `last` vagy `current` szerint. |

### Szófelhő

A `/wordcloud` a Discord-üzenetek szavainak gyakoriságát jeleníti meg, legfeljebb 200 szóval, fekete hátterű képen.

| Példa | Eredmény |
| --- | --- |
| `/wordcloud` | Mindenki, minden olvasható csatorna, összes eddigi év. |
| `/wordcloud csatorna:#általános userek:@példa1 @példa2 ev:2025` | A kiválasztott felhasználók 2025-ös üzenetei az adott csatornában. |
| `/wordcloud userek:@példa1 ev:2026` | Egy felhasználó 2026-os üzenetei minden olvasható csatornából. |
| `/wordcloud csatorna:#általános ev:all` | Az adott csatorna teljes előzménye, mindenkitől. |

Mindhárom paraméter opcionális. Megadott csatorna vagy fórum esetén a hozzá tartozó szálakat is figyelembe veszi; ha magát a szálat választod, csak azt. Több felhasználót szóközzel választhatsz el; konkrét év 2025-től kérhető.

<details>
<summary>Indexelés, folytatás és adatkezelés</summary>

- A `usr/wordcloud.sqlite3` index tárolja az üzenetekhez tartozó szerzőt, évet, csatornát és szóstatisztikát. A bot az új üzeneteket menet közben indexeli, a régebbi előzményeket pedig csatornánként pótolja. A Markov-korpusz ettől külön működik.
- A beolvasás közben folyamatjelző látható. Ha öt perc alatt nem fejeződik be, az indexelt adatokból részleges szófelhő készül; a **Folytatás** gombbal onnan folytatható, újraindítás után is.
- Az elfogadott töltelékszavak és a Discordos zajszavak kimaradnak a képből.
- A csatornák olvashatóságát a bot jogosultságai alapján ellenőrzi, nem a parancsot futtató felhasználó jogosultságai alapján. Érzékeny csatornákhoz ne adj felesleges hozzáférést a botnak. A már indexelt üzenetek utólagos szerkesztése és törlése nem feltétlenül jelenik meg azonnal.

</details>

### Közös órák – mióta nem történt meg?

A szerver tagjai közösen követhetik, mennyi idő telt el egy-egy esemény óta. Több, külön nevű óra is futhat egyszerre.

| Parancs | Funkció |
| --- | --- |
| `/timer indit nev:Megint elkésett` | Új óra indítása. |
| `/timer nullaz nev:Megint elkésett` | Az eltelt idő elmentése, majd az óra újraindítása. |
| `/timer allapot nev:Megint elkésett` | Az aktuális széria, legutóbbi nullázás, darabszám és statisztikák. |
| `/timer lista [oldal]` | A szerver órái, tízesével. |
| `/timer torles nev:Megint elkésett megerosites:True` | Az óra és előzményeinek végleges törlése. Csak az indítója vagy Manage Server joggal használható. |

A nevek 1–80 karakteresek, a kis-/nagybetű és fölösleges szóköz nem jelent új órát. A futó széria nem számít bele az átlagba és a minimum/maximum értékbe. Az idő újraindítás alatt is telik; az adatok a `usr/timers.sqlite3` fájlban maradnak.

### ruin ügyfélszolgálat

Bürokratikus paródia: az ügyintéző engedélyez, elutasít vagy értelmetlen hiánypótlást rendel el. Nincs valódi joghatása, szerepkör- vagy jogosultságváltozás, és nem küld pinget.

| Parancs | Funkció |
| --- | --- |
| `/hivatal kerveny targy:engedélyt kérek még egy sörre` | Új kérelem (3–300 karakter), nyilvános határozattal. |
| `/hivatal kerveny targy:egy ban erintett:@példa` | Kérelem megjelölt érintettel; a tárgyban szereplő valódi felhasználói tagek is számítanak. |
| `/hivatal fellebbezes iktatoszam:42` | Másodfokú, garantáltan eltérő, végleges határozat. |
| `/hivatal ugy iktatoszam:42` | Az ügyirat aktuális másolata, privát válaszban. |
| `/hivatal sajat` | Az öt legutóbbi saját vagy érintettként megjelölt ügy, privát válaszban. |

Naponta szerverenként öt új ügyet indíthat egy ember (budapesti éjfélkor nullázódik). Ügyenként összesen egy fellebbezés jár a kérelmezőnek vagy a megjelölt érintetteknek; a gombbal is indítható. A másodfok új nyilvános üzenet, az eredeti határozat megmarad. Az ügyek, limitek és a gombok állapota újraindítás után is működik a `usr/hivatal.sqlite3` adatbázissal.

### Naptár és emlékeztetők

| Parancs | Funkció |
| --- | --- |
| `/morning` | A reggeli üzenet kézi lekérése. |
| `/unnepnapok` | Az év hátralévő magyar munkaszüneti napjai. |
| `/release game:<játék>` | Játékmegjelenéshez, szezonhoz vagy ladder resethez Discord-esemény létrehozása jóváhagyás után; egyedi időpont is megadható. Nem folyamatos megjelenésfigyelő. |
| `/teletal setup channel:#általános role:@teletál hour:16 amount:2` | Teletál emlékeztető a hét utolsó munkanapján, a példában 16 és 17 órakor (budapesti idő szerint). |
| `/teletal status` | A következő emlékeztető időpontja. |
| `/teletal test` | Tesztüzenet küldése. |
| `/teletal disable` | Emlékeztetők kikapcsolása. |

A Teletál-csoport alapértelmezésben Manage Server jogot kér; a `/release` parancshoz a felhasználónak és a botnak is Manage Events jogra van szüksége.

### Emojik és szerepkörök

| Parancs | Funkció |
| --- | --- |
| `/yoink emoji:<emoji>` vagy `r!yoink <emoji>` | Másik szerver egyedi emojijának importálása, animációval együtt. |
| `/rolepicker_add role:<szerepkör>` | Kiosztható szerepkör hozzáadása (admin). |
| `/rolepicker_remove role:<szerepkör>` | Szerepkör eltávolítása a választható listáról (admin). |
| `/rolepicker_list` | Választható szerepkörök listája. |
| `/iam role:<szerepkör>` | Választható szerepkör felvétele. |
| `/iamnot role:<szerepkör>` | Saját választható szerepkör levétele. |

Emojit üzenetről is importálhatsz: válaszolj rá `r!yoink`-kal, vagy válaszd az Apps → Yoink emoji menüpontot (privát válasz). A forrásüzenet pontosan egy egyedi emojit tartalmazzon. Ha a név már foglalt, a kérő három percen belül új nevet adhat meg; a művelet megszakítható.

## Automatikus funkciók

### Markov-tanulás

A bot a szerver nem kizárt csatornáinak szövegeiből épít Markov-modellt, és megszólításra vagy válaszra is reagálhat. A `BOT_FRIENDS` listán szereplő botok kaphatnak pinggel választ, de az ő szövegükből nem tanul.

| Beállítóparancs | Funkció |
| --- | --- |
| `/config config_name:state_size value:2` | A Markov-modell állapotméretének beállítása; a `tries` is módosítható. |
| `/exclude_list command:add channel:#példa` | Csatorna kizárása a Markov-tanulásból. A `remove` visszavonja, a `list` listázza. |
| `/check_logs` | A szerver Markov-fájljainak mérete. |

### Linkjavítás

A bot automatikusan javítja az X/Twitter-, Instagram-, Reddit-, TikTok-, Facebook- és Kick-linkek embedjeit. Ahol támogatott, az eredeti link visszaállítása, másik szolgáltató vagy nyelvi beállítás is választható.

| Prefix parancs | Funkció |
| --- | --- |
| `r!linkfixer ki` / `r!linkfixer be` | Kikapcsolás/bekapcsolás szerverenként (Manage Server). |
| `r!linkfixer ki csatorna` / `r!linkfixer be csatorna` | Kikapcsolás/bekapcsolás az adott csatornában (Manage Channels). |
| `r!linkfixer allapot` | Aktuális beállítások. |

Slash formában a `/linkfixer` az `allapot` és `hol` mezőket használja. A szerver- vagy szülőcsatorna-tiltást a csatornaszintű bekapcsolás nem írja felül. A beállítások a `usr/linkfixer.json` fájlban maradnak.

### Napi üzenet

A reggeli cog minden nap a beállított UTC-időpontban küld üzenetet a szerverek rendszercsatornájára, ha oda írhat. A reggeli parancs, névnapok és ünnepnapok működéséhez szükséges adatok a projektben, illetve a helyi API-cache-ben találhatók.

### Játékidő-napló

Adatgyűjtés egy későbbi, szerverenkénti gamer Wrappedhez. Alapból minden szerveren ki van kapcsolva; csak a bot tulajdonosa kapcsolhatja be.

| Parancs | Funkció |
| --- | --- |
| `/jatekido bekapcs` | A mérés bekapcsolása az adott szerveren. |
| `/jatekido kikapcs` | A mérés leállítása; a futó menetek lezárulnak, az eddigi adat megmarad. |
| `/jatekido allapot` | Megy-e a mérés, mióta, ki kapcsolta be, hány menet van eddig és hány fut most. |

Bekapcsolt szerveren a bot 5 percenként megnézi a tagok „Playing” státuszát, és minden játékmenetet elment a `usr/playtime.sqlite3` `play_sessions` táblájába: szerver, felhasználó, játék, kezdés, utolsó észlelés, vége és dátum (budapesti idő szerint). Aki két bekapcsolt szerveren is bent van, mindkettőben külön menetet kap. A menet az utolsó olyan mintavételnél ér véget, amikor a játék még látszott; ha a bot nem futott, a kiesett idő nem számít bele. A botok kimaradnak. A parancsok guild-only-k, alapból rejtettek, és futáskor is ellenőrzik a bot tulajdonosát; a válaszok privátak. A működéshez a Presence intent szükséges.

## Üzemeltetés és fejlesztés

### Docker

A [Dockerfile](Dockerfile) Python 3.12 alapú image-et készít. A [docker-compose.yml](docker-compose.yml) a projekt GHCR-image-ét használja, és külön kötetbe csatolja a `.env` fájlt, valamint az `usr/` mappát. Saját telepítésnél a hostoldali útvonalakat, a szerverazonosítót és szükség esetén az image-et igazítsd a környezetedhez.

A meglévő, konfigurált Compose-telepítés frissítése:

~~~bash
docker compose pull
docker compose up -d
docker compose logs -f bot
~~~

A `master` ágra történő push a repó GitHub Actions workflow-jában image-buildet és VPS-deployt indíthat.

### Adatok és hibakeresés

- A `main.py` a belépési pont; a funkciók a `cogs/` mappában, a segédmodulok a `utils/` mappában, a statikus erőforrások a `res/` mappában vannak.
- Az `usr/` tartalmazza a futás közben felépített adatbázisokat, Markov-korpuszt és tartós beállításokat. Frissítés és újraindítás között őrizd meg; érdemes biztonsági másolatot készíteni róla. A csatornaüzenetekből származó adatok miatt ne oszd meg nyilvánosan.
- Ha egy cog nem tölt be, nézd meg a konzolt és a `ruinbot.log` fájlt. Ellenőrizd a jogosultságokat, az `.env` beállításait és a slash sync szerverazonosítóját.
- `r!ping` a késleltetés ellenőrzésére szolgál. A `r!sync` és a zenelejátszó vezérlőparancsai a bot tulajdonosának vannak fenntartva.

### Tesztek

~~~bash
python -m unittest discover -s tests
~~~

A fejlesztői útmutató az [AGENTS.md](AGENTS.md) fájlban található.
