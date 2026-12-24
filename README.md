ez csak cirkadián adjusztment nem igazi bruszt tesomsz.

szófelhő:
- `/wordcloud` — mindenki, minden olvasható csatorna, összes eddigi év.
- `/wordcloud csatorna:#általános userek:@példa1 @példa2 @példa3 ev:2025` — a megadott csatornában a megjelölt userek 2025-ös üzeneteiből csinál szófelhőt. Egy usert is megadhatsz, többet szóközzel egymás után.
- `/wordcloud userek:@példa1 ev:2026` — ugyanez 2026-ra, minden csatornában. Az év 2025-től kérhető.
- `/wordcloud csatorna:#általános ev:all` — az adott csatorna összes eddigi éve, mindenkitől.

Ha a csatornát üresen hagyod, minden olvasható csatornát néz. Ha szöveges csatornát, hangcsatornát vagy fórumot adsz meg, a hozzá tartozó szálakat is nézi; ha magát a szálat választod, csak azt. Üres userlista mindenkit jelent, üres év az összes eddigi évet. A Markov-korpusz (`usr/markov`) csak a szöveget őrzi, szerző és dátum nélkül, ezért a szófelhő a Discord csatornaelőzményeiből dolgozik. Az üzenetek szerzőjét, évét, csatornáját és szavait a `usr/wordcloud.sqlite3` indexeli: az új üzenetek menet közben bekerülnek, a régi előzményt csatornánként egyszer olvassa végig, utána csak az azóta jött üzeneteket kéri le. A parancs folyamatjelzőt mutat: `██████▒░░░░░░ 46%`. Ha a beolvasás 5 perc alatt nem ér véget, az addig indexelt üzenetekből rajzol, és a Folytatás gombbal onnan lehet tovább tölteni, akár többször, újraindítás után is. A gomb töltés közben nem indít második keresést. A felhő fekete hátterű, sűrű, vízszintes és függőleges szavakkal, legfeljebb 200 szóval. A jóváhagyott töltelékszavak és a Discordos zajszavak kimaradnak a felhőből, a régi indexelt adatokból is. Törölt üzenet, illetve olyan csatorna, amihez nincs Read Message History joga, kimarad. Nincs új függőség vagy `.env` beállítás; a cog automatikusan betöltődik, a parancs a következő induláskori slash sync után jelenik meg.

### Szerver Wrapped
- `/wrapped ev:2026` — tízrészes éves szerverösszefoglaló; az év elhagyva az aktuális budapesti év.
- `/wrapped_cancel` — a jelenlegi beolvasás megszakítása; mindkét parancsot kizárólag a bot tulajdonosa használhatja (a bot saját tulajdonos-ellenőrzése alapján). Alapból le vannak tiltva a normál tagoknak; Discord-adminok láthatják őket, de nem futtathatják, ha nem a bot tulajdonosai. Ha a bot tulajdonosa nem admin az adott szerveren, a szerver Integrációk beállításaiban külön engedélyezni kell neki a két slash parancsot. A kész összefoglaló továbbra is nyilvános.

A bot az adott és az előző naptári év elérhető üzeneteit olvassa (Budapest idő szerint, az indítás pillanatáig), egyszerre legfeljebb négy csatornában. Csak mindenki számára olvasható csatornákat, azok nyilvános aktív/archivált szálait és fórumposztjait veszi figyelembe, kizárja a privát szálakat, valamint a megtekintési vagy előzményjogot tiltó role-/tag-felülírásokat. Csak ilyen csatornában indítható és publikálható. Közzététel előtt újra ellenőrzi a jogokat. Nem menti a nyers üzeneteket, és nem használja/módosítja a szófelhő SQLite indexét; minden futás friss előzményből számol. A linkek eredeti üzenetekre mutatnak, nem küld ki üzenetszöveget vagy közvetlen GIF-URL-t. A ranglista nem pingeli a tagokat.

A tíz rész: üzenetek/szavak/aktív tagok/képek/linkek; szókincs és gyakoriságnövekedés; legtöbb reakciót kapott öt üzenet; csúcsnap; emojik/reakciók/matricák/ismételt GIF-linkek; csatornarangsor; óránkénti heti hőtérkép; havi kulcsszavak és visszatérő szópárok; yap-ranglista; havi aktivitás és előző év összehasonlítása. A tíz rész külön, 1080×1350 képpontos, űropera hangulatú infografika (10 PNG egy Discord-üzenetben); a szófelhő és hőtérkép a megfelelő kártyán jelenik meg. A H1–H5, D1 és G1–G3 ugrólinkek a képek mellett vannak. A kártyák valódi NASA űrfelvételeket és saját fekete-fehér űrhajódíszeket használnak; az [űrfotók forrásai](res/wrapped/CREDITS.md) itt találhatók. A kártyák alternatív szöveget is kapnak. A bot a Discordon elérhető neveket használja, kilépett tag esetén azonosítót jelenít meg. A szavak/emoji/kifejezések szöveg-alapú közelítések (nem AI-témafelismerés); a szópárok számlálója 100 000 egyedi kifejezésnél korlátozott, amit az eredmény jelez. A reakciók a lekéréskor látható darabszámok, nem az adott évben történt reakciók. Az előző teljes évhez hasonlítja az aktuális, esetleg még nem teljes évet. A tagok a vizsgált időszakban üzenetet küldő, nem bot felhasználók; a bot-, webhook- és rendszerüzenetek kimaradnak. Képek: csatolmányok, a GIF-rangsor felismerhető GIF-linkek alapján készül.

A folyamatjelző a beolvasott üzeneteket és elkészült csatornákat mutatja, nem becsült százalékot. Hosszú historynál percekig vagy tovább futhat a Discord API rate limitje miatt; a bot saját üzenetét frissíti, így nincs 15 perces interakciós token-korlát. Szerverenként egy futás lehet. Ha a bot újraindul, jogosultság változik vagy hiba történik, a futást újra kell indítani; hiányos összefoglalót nem publikál. A szövegstatisztikához Message Content intent kell. Nincs új függőség vagy konfiguráció, a cog a következő induláskori slash sync után érhető el.

közös órák – mióta nem történt meg?
- `/timer indit nev:Cserna elkésett` — elindít egy új órát mostantól. Több külön nevű óra futhat egyszerre, szerverenként külön.
- `/timer nullaz nev:Cserna elkésett` — megint megtörtént: elmenti az előző széria hosszát, és újraindítja az órát. A nullázás nem törli a korábbi statokat.
- `/timer allapot nev:Cserna elkésett` — mostani széria, legutóbbi nullázás ideje és kezdeményezője, nullázások száma, átlagos, legrövidebb és leghosszabb lezárt széria.
- `/timer lista` vagy `/timer lista oldal:2` — a szerver órái, tízesével. A névmezőkben automatikus kiegészítés segít.
- `/timer torles nev:Cserna elkésett megerosites:True` — végleg törli az órát és a statjait; csak az indítója vagy Manage Server joggal használható.

Az órák közösek: a szerver bármelyik tagja indíthat és nullázhat. A nevek 1–80 karakteresek; kis-/nagybetű, fölösleges szóköz és azonos Unicode-alak nem hoz létre külön órát. Az indítás azt jelenti, hogy az esemény most történt meg; az első lezárt széria az indítástól az első nullázásig tart. Az átlag/min/max csak a lezárt szériákat számolja, a most futót nem. A kiírt eltelt idő a lekérés pillanatában érvényes; frissítéshez kérd le újra az állapotot.

Az órák és a nullázási előzmények a `usr/timers.sqlite3` fájlban maradnak meg, újraindítás alatt is telik az idő. Nincs új függőség vagy `.env` beállítás; a cog automatikusan betöltődik, a parancsok a következő induláskori slash sync után jelennek meg.

setup:
Python 3.12-t használj, a Docker image is ezen fut.\
Csinalsz magadnak discord botot meg tokent hozza https://discord.com/developers/applications  
A Developer Portalon a Bot alatt bekapcsolod mindharom Privileged Gateway Intentet (Presence, Server Members, Message Content), a kod mindet keri.\
Meghivod sajat szerverre `bot` es `applications.commands` scope-pal.\
Legyen joga latni a csatornat, olvasni az elozo uzeneteket, irni, fajlt kuldeni es embedet berakni; linkjavitasnal az eredeti embed elrejtesehez Manage Messages, rolepickerhez Manage Roles es a kiosztando role-ok fole rakott bot role, a `/release`-hez neked es a botnak is Manage Events kell.\
A projekt mappajabol dolgozol, csinalsz egy `usr` mappat, ha meg nincs (`mkdir usr`); az adatbazist meg a tobbi allapotot a bot rakja bele.\
Az `.env-example`-t lemasolod `.env` neven, beirod a `DISCORD_TOKEN`-t meg a `CHANNEL` csatorna ID-t, ahova irja h na re.\
A `MORNING_HOUR` / `MORNING_MINUTE` is legyen kitoltve, kulonben a reggeli cog nem tolt be. UTC-ben ertendo: a pelda szerinti 7:00 itthon telen 8, nyaron 9.\
Imgflip fiokadat csak az Imgflip-es memekhez kell, a tobbi opcionalis cucc maradhat uresen.\
A sajat szervered ID-jara atirod a `232227916036046849`-et a `main.py` fajlban, az indulaskori slash sync ezt hasznalja.\
Requirementset felrakod: `python -m pip install -r requirements.txt` (erdemes virtualenvben).\
Elinditod ugyanebbol a mappabol: `python main.py`. Prefix: `r!`, a slash parancsokat indulaskor szinkronizalja.\
Ha valami nem tolt be, nezd a konzolt meg a `ruinbot.log`-ot. A `usr` mappat tartsd meg ujrainditas/frissites kozott, ott laknak az adatok.\

bot-baratok (opcionalis):  
.env-be BOT_FRIENDS=<bot user id, vesszovel tobbet> — az itt felsorolt botok taggelhetik/replyzhetik a ruinbotot es valaszt kapnak (pinggel), minden mas bot tovabbra is ignoralva. A bot-barat szovegebol NEM tanul a markov.
linkjavitas ki/be (opcionalis):  
`r!linkfixer ki` — az egesz szerveren kikapcsolja (Manage Server jog kell), `r!linkfixer ki csatorna` — csak abban a csatornaban (Manage Channels jog kell), `r!linkfixer be` visszakapcsolja, `r!linkfixer allapot` megmutatja. A beallitas a usr/linkfixer.json-ben marad meg.
A csatornaszintu allapot a szerver es thread eseten a szulocsatorna tiltasat is jelzi; a `be csatorna` ezeket nem irja felul.
A Facebook-linkeket (facebook.com, www/m/mbasic/web valtozatok) facebed.com linkekre javitja, az eredeti utvonallal es query parameterekkel.

emoji import:
`/yoink emoji:<emoji>` vagy `r!yoink <emoji>` — masik szerver egyeni emojijat hozzaadja az eredeti nevevel (az animaciot is megtartja). Neked es a botnak is Create Expressions vagy Manage Expressions jog kell.
Mas uzenetebol is megy: valaszolj ra `r!yoink`-kal (a botnak Read Message History jog kell), vagy az uzenet menujeben Apps → Yoink emoji. Az uzenet pontosan egy egyeni emojit tartalmazzon, mas szoveg nelkul. Mindig annak a szervernek az emojijaihoz adja hozza, ahol hasznalod; az Apps valaszat csak te latod.
Ha mar van ilyen nevu emoji, megmutatja a kettot, es csak az eredeti kero erositheti meg a hozzaadast az „Igen, masik nevvel” gombbal; ekkor egy uj, meg szabad nevet kell megadnia. A „Megse” gomb megszakitja, a kerdes 3 perc utan lejar.

ruin ügyfélszolgálat:
`/hivatal kerveny targy:engedélyt kérek még egy sörre` — a hivatal iktatja a kérelmet, és nyilvános határozatot hoz: engedély, elutasítás vagy teljesen értelmetlen hiánypótlás. Saját ügyintéző, indoklás, bizonyítékok, krumplis pecsét. A kérelem 3–300 karakter lehet.
Az „Ezt megfellebbezem” gombbal vagy `/hivatal fellebbezes iktatoszam:42` paranccsal a kérelmező vagy bármelyik megjelölt érintett kérhet másodfokot. Ügyenként összesen egy fellebbezés jár, nem fejenként. A másodfok garantáltan más döntést hoz, de nem feltétlenül jobbat, és végleges. A jogerős határozat új, nyilvános üzenetként jelenik meg abban a csatornában, ahol fellebbezel; az eredeti iratot nem szerkeszti át. Ez a privát ügyiratmásolat gombjáról indított fellebbezésre is igaz. A hibákat csak a kezdeményező látja; az eredeti gomb újbóli megnyomásakor jelzi, ha az ügy már jogerős.
Másról is adhatsz be kérelmet: `/hivatal kerveny targy:@Cserna-nak egy ban` — a Discord valódi felhasználói megjelölését használd, ne csak begépeld a nevet. A tárgy összes megjelölt felhasználója érintett lesz. Az opcionális `erintett` mezőben a Discord tagválasztójával is megadhatsz valakit, például `/hivatal kerveny targy:egy ban erintett:@Cserna`. A határozat külön felsorolja az érintetteket; a tagek megjelennek, értesítési ping nincs. Szerepkör és @everyone nem ad fellebbezési jogot. A régi ügyek tárgyában megőrzött felhasználói tageket az első frissített induláskor átvesszük.
`/hivatal ugy iktatoszam:42` — az adott szerver ügyiratának aktuális másolata, csak neked. `/hivatal sajat` — az öt legutóbbi ügyed, beleértve azokat is, amelyekben megjelölt érintett vagy. Régebbi iratok számmal továbbra is lekérhetők.
Fejenként és szerverenként napi 5 új ügy, a limit budapesti éjfélkor újraindul; a fellebbezés nem fogyaszt sorszámot. Az ügyek, limitek és fellebbezések a `usr/hivatal.sqlite3` fájlban maradnak meg. A gombok újraindítás után is működnek. Nincs új függőség vagy konfiguráció; a cog automatikusan betöltődik, a slash parancsok a szokásos induláskori sync után jelennek meg.
Ez végig paródia: nincs valódi joghatás, díj, szerepkör- vagy jogosultságváltozás, és senkit nem pingel.
Az ügyintéző- és hivatalnevek a közös `res/adjective.json` több ezer melléknevét használják. Az indoklások két részből állnak; külön bővítettük a bizonyítékokat, utasításokat és másodfokú indokokat is. Szerverenként az utolsó 20 határozat szövegelemeit kerüli a generátor, ezt az előzményt is megőrzi újraindításkor. Az eredeti ügyiratok szövege nem változik meg a frissítéstől.
