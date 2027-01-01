#!/usr/bin/env python3
"""Construit et met à jour le catalogue de NGA TELE : channels.json et playlist.m3u.

1. Télécharge les listes publiques iptv-org et Free-TV.
2. Ne garde que les flux rattachés à leur diffuseur (voir « preuve » plus bas) : figurer dans ces listes ne suffit pas,
   car elles mêlent flux officiels et copies.
3. Teste chaque flux, supprime les doublons, range et numérote les chaînes.
4. Cherche à chaque passage de nouvelles chaînes dont le site officiel contient l'adresse du flux.

Preuve exigée pour chaque flux, l'une des trois :
  - « domaine » : il est servi depuis le nom de domaine du site officiel de la chaîne ;
  - « revue »   : son hébergeur a été rattaché au diffuseur à la main (liste REVIEWED) ;
  - « site »    : une page du site officiel, ou le lecteur qu'elle intègre, contient son adresse.

Usage : python update_channels.py [--sans-test | --recherche MINUTES]
"""
import argparse
import asyncio
import csv
import datetime
import hashlib
import html
import io
import ipaddress
import json
import re
import sys
import tarfile
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlparse

import aiohttp

ROOT = Path(__file__).resolve().parent
CHANNELS_JSON = ROOT / "channels.json"
PLAYLIST_M3U = ROOT / "playlist.m3u"
VERIFICATION = ROOT / "data" / "verification-mali.csv"
STATE = ROOT / "data" / "etat.json"

IPTV_ORG_STREAMS = "https://codeload.github.com/iptv-org/iptv/tar.gz/refs/heads/master"
IPTV_ORG_DATABASE = "https://codeload.github.com/iptv-org/database/tar.gz/refs/heads/master"
FREE_TV = "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlist.m3u8"

# Même identité que l'application : un flux qui refuse l'application ne doit pas entrer dans le catalogue.
USER_AGENT = "NGATele/1.0"
BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"

STREAM_TIMEOUT = 5
PAGE_TIMEOUT = 8
PARALLEL_STREAMS = 100
PARALLEL_SITES = 80
MAX_PLAYLIST = 64 * 1024
MAX_PAGE = 600_000
MAX_PAGES_PER_SITE = 14
MAX_SCRIPTS_PER_PAGE = 4
DISCOVERY_PER_RUN = 400
DISCOVERY_SECONDS = 180
RETRY_DAYS = 30

# Une panne passagère ne retire pas une chaîne vérifiée au Mali : il faut plusieurs échecs de suite (un passage toutes les 6 heures).
FAILURES_BEFORE_REMOVAL = {"mort": 2, "muet": 4}
# Sous ces parts, c'est le réseau du robot qui est en cause : rien n'est publié et aucun échec n'est compté.
MIN_ANSWERS = 0.5
MIN_SHARE = 0.7

LEGAL_NOTICE = (
    "NGA TELE ne diffuse que des flux publics, gratuits et en clair, mis en ligne par leurs diffuseurs. "
    "Aucun flux n'est hébergé, copié ou déchiffré ici. Les noms, logos et programmes appartiennent à leurs propriétaires. "
    "Un diffuseur peut demander le retrait de sa chaîne en ouvrant un ticket (« Issue ») sur ce dépôt."
)

SECOND_LEVEL = {"co", "com", "org", "net", "gov", "ac", "tv", "edu", "or", "gob", "go"}

# Offres payantes, plateformes d'agrégation, contenus aux droits douteux, domaines partagés, médias sous sanctions.
EXCLUDED_DOMAINS = set("""
gia.tv dominicanchannels.com canalesdominicanos.live mxplus.tv lorini.net radiosdeguate.com
antenaplay.ro newworldtv.com dens.tv tarangplus.in olidigital.in stingray.com liveone.com foxbusiness.com giatvcdn.com
botflix.tv j00r.us whiplash.cc antenna-tv.com wns.live toonamiaftermath.com thatsoretro.com zillarbarta.com foxkidstv.be 247box.live
phil.rocks platform-iuoamc.uk ctbperth.net.au persiana.live avatv.live oxir.live yourtime.tv
dpdns.org pp.ua dn.ua od.ua zp.ua servers10.com intervenhosting.net hostingcaaguazu.com opencaster.com mediaserver.com.co
rttv.com rt.com beltelecom.by smotrim.ru ntv.ru tvzvezda.ru 1tvcrimea.ru rbc.ru presstv.ir snn.ir
""".split())
SANCTIONED_DOMAINS = set("rttv.com rt.com beltelecom.by smotrim.ru ntv.ru tvzvezda.ru 1tvcrimea.ru rbc.ru presstv.ir snn.ir".split())
EXCLUDED_CHANNELS = {"TV5MondeAsia.fr", "TV5MondeEurope.fr", "TV5MondeFranceBelgiumSwitzerlandMonaco.fr", "TV5MondePacific.fr", "TV5MondeStyle.fr", "NHKWorldPremium.jp", "AlManar.lb", "UNews.lb",
                     "Belgorod24.ru", "Groznyj.ru", "Primired.ar", "RedLine.ru", "Soyuzny.ru", "BotflixKids.us", "RajdhaniTV.bd", "TLPlus.sv", "TLPlusSantaAna.sv"}

# Nom de la chaîne (expression régulière) -> hébergeurs que le diffuseur utilise pour sa diffusion gratuite en ligne.
REVIEWED = {
    # Afrique : chaînes publiques et privées gratuites
    r"RTB|RTB 3|Impact TV|Espace TV|Kalac TV|Chada TV": r"\.infomaniak\.com$",
    r"ORTB TV|Benin TV Junior|Tele Tchad|NTV|Miracle TV\+": r"\.streamakaci\.tv$",
    r"Medi1TV .*|AL24 News": r"\.easybroadcast\.io$",
    r"CRTV|CRTV News|GMS TV|SunuLabel TV|Qausain TV": r"\.acangroup\.org$",
    r"SABC News": r"^sabconetanw\.cdn\.mangomolo\.com$",
    r"2M Monde|Libya Al Wataniya|Sudan TV|Al Ekhbariya|Al Quran Al Kareem TV|Al Saudiya|Al Sunnah Al Nabawiyah TV|KTV 1|KTV News": r"^cdn-globecast\.akamaized\.net$",
    r"NBC 1": r"\.nbcplus\.na$",
    r"7 Info": r"^stream\.7info\.net$",
    r"Benin Web TV": r"^stream\.beninwebtv\.bj$",
    r"Eden TV": r"^rtmp\.edentv\.bj$",
    r"News Central": r"\.newscentral\.ng$",
    r"Wazobia Max TV .*": r"^wazobia\.live$",
    r"Inooro TV": r"\.royalmedia\.co\.ke$",
    r"Salt TV": r"^stream\.salttelevision\.com$",
    r"El-Heddaf TV": r"^live\.elheddaftv\.com$",
    r"Bukedde TV [12]|TV West|Wan Luo TV|Tooro TV|Ark TV": r"\.hydeinnovations\.com$",
    r"A2i .*|CNM TV|Louga TV|SenJeunes TV": r"^stream\.sen-gt\.com$",
    r"El Watania [12]": r"\.tanitweb\.net$",
    r"TBC1|TBC2|Tanzania Safari Channel": r"^stream-134630\.castr\.net$",
    r"D3 TV|My Righteous TV|Panafrican Media TV|Chosen TV English|Bride TV|BCS StarCross TV|Coza TV|Flame TV|Salvation TV|Itage TV|Nigbati|Rave TV|New Vision TV|Synagogue TV|ACNN|Homebase TV|NuView TV|ROV TV|Yadah TV|3ABN TV Uganda": r"\.bozztv\.com$",
    r"AP TV|GTV|Lixdof TV|MOGPA TV Plus|Mereja TV|Kingsview TV|LN247|LoveWorld Arabic|UTV Africa|Waffi TV|SOS Docteur TV|Gugudde TV|GNF TV": r"\.5centscdn\.com$",
    r"Isibo TV|KC2|Rwanda TV|TV10|Muzangala TV|OTV|Plus TV Africa|TeleMusik Senegal|Aghapy TV|Koogi TV": r"\.streamlock\.net$",
    r"3 Stones TV|CMTv Kenya|Capuchin TV|Clergy TV|EBN TV|Elevate TV|GBS TV|GTN TV|HLC TV|ICTV|Kass TV|Lolwe TV|Luyaa TV|MERU TV|MOF TV|Nice TV Kenya|Njata TV|Pillar TV|Raia TV|UTV|Dodoma TV": r"^goliveafrica\.media$",
    r"Somali National TV|SNTV Daljir|Arlaadi TV|Dacwa TV|Saab TV": r"^ap02\.iqplay\.tv$",
    r"Puntland TV|SBC TV": r"\.mediavisionuae\.com$",
    r"BTL TV|Heaven Bound TV|JCM TV|Mashariki TV|Muugi TV|Ndurumeni TV|Urejesho TV Africa|YOUNIB Media TV": r"^goliveafrica\.media$",
    r"Esaie 45 Tele|Baraka Television|Espoir TV|Le Monde en 24h|RL PRO TV|Champion TV|Exploits TV": r"^stream\.berosat\.live$",
    r"AMusic Channel|Morning Cloud TV|Silverbird News 24|Sunna TV": r"^viewmedia\d+\.bozztv\.com$",
    r"CAM 10 TV|TR24 Television": r"^stream\.it-innov\.com$",
    r"Diaspora 24|Seneweb TV": r"\.pro-fhi\.net$",
    r"Tayari West TV": r"\.hydeinnovations\.com$",
    r"Congo Planet Television": r"\.congoplanet\.com$",
    r"SABC Lehae": r"^sabctretalh\.cdn\.mangomolo\.com$",
    r"TV Mana Mocambique": r"\.manasat\.com$",
    # Chaînes servies depuis le domaine de leur propre groupe
    r"Maldives TV": r"^lana\.psm\.mv$",
    r"Al Arabiya.*": r"\.alarabiya\.net$",
    r"Asharq .*": r"\.asharq\.com$",
    r"NTD TV.*": r"\.ntdtv\.com$",
    r"EBS .*": r"\.ebs\.co\.kr$",
    r"Madani Channel.*": r"\.madanichannel\.tv$",
    r"Telecontacto": r"\.grupomediosdelnorte\.com$",
    r"PBS Kids.*": r"\.pbskids\.org$",
    # Grands diffuseurs internationaux gratuits
    r"Africanews .*|Euronews .*": r"^cdn-euronews\.akamaized\.net$",
    r"DW.*": r"^dwamdstream\d+\.akamaized\.net$",
    r"Arirang .*": r"^amdlive-ch\d+-ctnd-com\.akamaized\.net$",
    r"Al Jazeera.*": r"\.getaj\.net$",
    r"TRT .*": r"^tv-trt.*\.medya\.trt\.com\.tr$",
    r"NHK World.*": r"^(nhkwlive|masterpl|media-tyo).*(nhk\.jp|akamaized\.net|nhkworld\.jp)$",
    r"ABC News Live.*": r"^abcnews-(livestreams|streams)\.akamaized\.net$",
    r"KTO": r"^live-kto\.akamaized\.net$",
    r"Red Bull TV": r"^rbmn-live\.akamaized\.net$",
    r"Current Time TV": r"^rfe-ingest\.akamaized\.net$",
    r"Canal Parlamento|Congreso de los Diputados .*": r"^congresodirecto\.akamaized\.net$",
    # Sport : chaînes publiques et chaînes gratuites de fédérations, de clubs ou de groupes privés
    r"Africa 24 Sport": r"^africa24\.vedge\.infomaniak\.com$",
    r"CRTV Sports.*": r"\.acangroup\.org$",
    r"Bahrain Sports [12]": r"^5c7b683162943\.streamlock\.net$",
    r"KTV Sport( Plus)?": r"^kwtsp\w+\.cdn\.mangomolo\.com$",
    r"Oman Sports TV": r"^partneta\.cdn\.mgmlcdn\.com$",
    r"Al Iraqia Sport": r"^imn-live\.esite-lab\.com$",
    r"More Than Sports TV": r"^mts1\.iptv-playoutcenter\.de$",
    r"Sportitalia( Solocalcio)?": r"^distribution\.sportitalialive\.it$",
    r"SuperTennis": r"^live-embed\.supertennix\.hiway\.media$",
    r"TVR Sport": r"^tvr-sport\.lg\.mncdn\.com$",
    r"Realitatea Sportiva": r"^stream\.realitatea\.net$",
    r"San Marino RTV Sport": r"^d2hrvno5bw6tg2\.cloudfront\.net$",
    r"Real Madrid TV( English)?": r"^rmtv\.akamaized\.net$",
    r"CBS Sports Golazo Network": r"\.airspace-cdn\.cbsivideo\.com$",
    r"30A Golf Kingdom": r"^30a-tv\.com$",
    r"Esport3": r"^directes-tv-int\.3catdirectes\.cat$",
    r"YES": r"^lana\.psm\.mv$",
    r"Futbol": r"^live\.teleradiocom\.tj$",
    r"NASA.*": r"(^|[-.])nasa.*\.(akamaized\.net|gov)$",
}

# Domaines au nom de la chaîne, contrôlés à la main, quand le site connu est absent ou différent.
OWN_DOMAINS = set("""
aljawadain.org asil.tv bucovinatv.ro cjonstyle.net canaloncelive.tv conexion.com.ve cool-channel.com crealatv.com dalitv.com.tw
eac-news.com eltv.az evi-tv.com ekoturk.net guarotv.net hamburg1.de happyradio.fm i-news.tv imagenuniversaltv.net lavozdemaria.com
larivision.net msjtv.com mahotsavtv.com meteonews.net milliy.tv ninatv.cl newsnation81.com oromar.tv palmundofm.cl rajtv.tv
rtvhorizon.nl rtvmaastricht.nl rtvnoord.nl rtvwesterwolde.nl radioaalsmeer.nl rionitv.com rockantenne.de sangeorztv.ro sferatv.pl
showplus.tv skyfolk.mk studiorhedenlive.nl syritv.al tbnbaltia.eu tgrthaber.com tvkujawy.pl tvufop.com.br tvavicenza.it tvnet.lv
tainolivetv.com telesafor.com teleunotv.cr telemia.tv thaichaiyo.tv toronto360.tv valamtv.in yoltv.com
""".split())
# Hébergeurs réservés aux télévisions publiques locales : mairies, écoles, associations.
PUBLIC_ACCESS = {"cablecast.tv", "telvue.com", "swagit.com"}

AFRICA = (
    "ML BJ BF CV CI GM GH GN GW LR MR NE NG SN SL TG "  # Ouest, le Mali en tête
    "CM CF TD CG CD GQ GA ST AO DZ EG LY MA SD TN EH BI KM DJ ER ET KE MG MU RW SC SO SS TZ UG BW LS MW MZ NA SZ ZA ZM ZW"
).split()

# Catégories de l'application, par ordre de priorité, et plage de numéros de chacune.
CATEGORIES = {
    "Mali & Afrique": (1, 499),
    "Sport": (500, 699),
    "Information": (700, 1199),
    "Cinéma & Séries": (1200, 1399),
    "Musique": (1400, 1799),
    "Documentaires": (1800, 1899),
    "Jeunesse": (1900, 2099),
    "Culture & Religion": (2100, 2999),
    "Généraliste": (3000, 8999),
}
OVERFLOW = 9000
THEMES = [
    ("sports", "Sport"), ("news", "Information"), ("business", "Information"), ("weather", "Information"),
    ("kids", "Jeunesse"), ("animation", "Jeunesse"), ("music", "Musique"),
    ("movies", "Cinéma & Séries"), ("series", "Cinéma & Séries"), ("classic", "Cinéma & Séries"),
    ("documentary", "Documentaires"), ("science", "Documentaires"), ("culture", "Culture & Religion"), ("religious", "Culture & Religion"),
]


@dataclass
class Stream:
    channel: str
    feed: str
    url: str
    height: int = 0
    part_time: bool = False
    geo_blocked: bool = False
    proof: str = ""


@dataclass
class State:
    """Mémoire entre deux passages : numéros attribués, échecs de suite, preuves trouvées et adresses déjà essayées."""
    numbers: dict = field(default_factory=dict)
    failures: dict = field(default_factory=dict)
    proofs: dict = field(default_factory=dict)
    tried: dict = field(default_factory=dict)

    @classmethod
    def load(cls):
        return cls(**json.loads(STATE.read_text("utf-8"))) if STATE.exists() else cls()

    def save(self):
        STATE.write_text(json.dumps(vars(self), ensure_ascii=False, indent=0, sort_keys=True) + "\n", "utf-8")


def key(url):
    return hashlib.sha256(url.encode()).hexdigest()[:12]


# --- Preuves -----------------------------------------------------------------------------------------------------------

def registrable(host):
    parts = host.lower().split(".")
    keep = 3 if len(parts) > 2 and len(parts[-1]) == 2 and parts[-2] in SECOND_LEVEL else 2
    return ".".join(parts[-keep:])


def allowed(channel):
    """Écarte d'emblée les chaînes adultes, fermées ou exclues."""
    site = registrable(urlparse(channel["website"]).hostname or "")
    return channel["is_nsfw"] != "TRUE" and not channel["closed"] and channel["id"] not in EXCLUDED_CHANNELS and site not in EXCLUDED_DOMAINS


def same_name(name, domain):
    """« Tele Uno » et teleunotv.cr : le domaine porte le nom de la chaîne, à « tv » ou « live » près."""
    def short(text):
        return re.sub(r"^tv|(tv|live)+$", "", fold(text)) or fold(text)

    return short(name) == short(domain.partition(".")[0])


def evidence(channel, host, page=""):
    domain = registrable(host)
    if domain in SANCTIONED_DOMAINS:
        return ""
    if page:
        return "site"
    if domain in EXCLUDED_DOMAINS:
        return ""
    if domain == registrable(urlparse(channel["website"]).hostname or ""):
        return "domaine"
    if domain in PUBLIC_ACCESS:
        return "revue"
    if domain in OWN_DOMAINS and same_name(channel["name"], domain):
        return "revue"
    if any(re.fullmatch(name, channel["name"]) and re.search(pattern, host) for name, pattern in REVIEWED.items()):
        return "revue"
    return ""


def usable(url):
    """Une adresse à jeton expire, une adresse privée n'est pas publique."""
    address = urlparse(url)
    host = address.hostname or ""
    if address.scheme not in ("http", "https") or "." not in host or address.path.endswith(".php"):
        return False
    # Un identifiant ou un mot de passe dans l'adresse n'est pas destiné au public.
    if re.search(r"token|sid=|hash|expires|auth|sig=|[?&](p|pass|password|u|user|username)=", url, re.I) or re.search(r"[\s\"<>]", url):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


# --- Listes publiques --------------------------------------------------------------------------------------------------

def parse_m3u(text):
    """Donne (attributs, nom, adresse, flux protégé par un en-tête)."""
    info, protected = None, False
    for line in map(str.strip, text.splitlines()):
        if line.startswith("#EXTINF"):
            info, protected = line, "http-referrer" in line or "http-user-agent" in line
        elif line.startswith("#"):
            protected = protected or line.startswith(("#EXTVLCOPT", "#KODIPROP"))
        elif line and info:
            yield dict(re.findall(r'([\w-]+)="([^"]*)"', info)), info.rsplit(",", 1)[-1].strip(), line, protected
            info = None


def iptv_org_streams(archive):
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            if member.isfile() and re.match(r"[^/]+/streams/[^/]+\.m3u$", member.name):
                for attributes, title, url, protected in parse_m3u(tar.extractfile(member).read().decode("utf-8", "replace")):
                    channel, _, feed = attributes.get("tvg-id", "").partition("@")
                    if channel and not protected:
                        height = re.search(r"\((\d+)[pi]\)", title)
                        yield Stream(channel, feed, url, int(height[1]) if height else 0, "[Not 24/7]" in title, "[Geo-blocked]" in title)


def database(archive):
    names = ("channels", "feeds", "languages", "logos", "blocklist")
    tables = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar:
            found = re.match(r"[^/]+/data/(\w+)\.csv$", member.name)
            if found and found[1] in names:
                tables[found[1]] = list(csv.DictReader(io.StringIO(tar.extractfile(member).read().decode("utf-8"))))
    return tables


def fold(name):
    """« Télé Mali (720p) [Not 24/7] Ⓨ » et « TELE MALI » donnent la même clé."""
    name = re.sub(r"\(\d+[pi]\)|\[[^]]*\]|[Ⓐ-ⓩ]", "", name)
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", name.lower())


def free_tv_streams(text, channels):
    """Free-TV n'a pas les mêmes identifiants : on rapproche par nom et pays, sans deviner en cas d'homonymes."""
    by_name = defaultdict(set)
    for channel in channels.values():
        for name in [channel["name"], *channel["alt_names"].split(";")]:
            if fold(name):
                by_name[fold(name), channel["country"]].add(channel["id"])
    for attributes, title, url, protected in parse_m3u(text):
        country = attributes.get("tvg-country") or attributes.get("tvg-id", "").rpartition(".")[2]
        found = by_name.get((fold(title), country.upper()), ())
        if len(found) == 1 and not protected:
            yield Stream(next(iter(found)), "", url, geo_blocked="Ⓖ" in title)


# --- Réseau ------------------------------------------------------------------------------------------------------------

class Refused(Exception):
    def __init__(self, status):
        self.status = status


async def read(session, url, agent, limit, seconds):
    timeout = aiohttp.ClientTimeout(total=seconds)
    async with session.get(url, headers={"User-Agent": agent}, timeout=timeout) as response:
        if response.status != 200:
            raise Refused(response.status)
        body = bytearray()
        # Un flux direct n'a pas de fin : on s'arrête à la limite.
        async for part in response.content.iter_chunked(16 * 1024):
            body += part
            if len(body) >= limit:
                break
        return str(response.url), body[:limit].decode("utf-8", "replace").lstrip("\ufeff \r\n")


async def health(session, url):
    """« ok », « mort » (adresse disparue ou contenu invalide), « refus » (accès refusé au robot) ou « muet » (pas de réponse)."""
    try:
        base, text = await read(session, url, USER_AGENT, MAX_PLAYLIST, STREAM_TIMEOUT)
        if ".m3u8" not in url and not text.startswith("#EXTM3U"):
            # Certaines listes donnent la page web de la chaîne à la place de son flux.
            return "ok" if text and not re.match(r"(<\?xml[^>]*>\s*)?(<!--.*?-->\s*)*<(!doctype html|html|head)\b", text, re.I | re.S) else "mort"
        if not text.startswith("#EXTM3U"):
            return "mort"
        lines = [line.strip() for line in text.splitlines()]
        start = next((i for i, line in enumerate(lines) if line.startswith("#EXT-X-STREAM-INF")), None)
        if start is None:
            return "ok" if "#EXTINF" in text else "mort"
        # Une liste principale peut répondre alors que ses variantes n'existent plus : on ouvre aussi la première.
        variant = next((line for line in lines[start + 1:] if line and not line.startswith("#")), None)
        if not variant:
            return "mort"
        _, text = await read(session, urljoin(base, variant), USER_AGENT, MAX_PLAYLIST, STREAM_TIMEOUT)
        return "ok" if text.startswith("#EXTM3U") else "mort"
    except Refused as e:
        return "refus" if e.status in (401, 403, 429, 451) else "muet" if e.status >= 500 else "mort"
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
        return "muet"


async def check(session, urls):
    slots = asyncio.Semaphore(PARALLEL_STREAMS)

    async def one(url):
        async with slots:
            return url, await health(session, url)

    return dict(await asyncio.gather(*(one(url) for url in urls)))


# Scripts du lecteur : l'adresse du flux y est souvent écrite plutôt que dans la page.
SCRIPT = re.compile(r"""<script[^>]*?\ssrc\s*=\s*["']([^"'#]+)""", re.I)
LIBRARY = re.compile(r"jquery|bootstrap|wp-includes|analytics|gtag|recaptcha|cloudflare|googlesyndication|hls(\.min)?\.js|video(\.min)?\.js|jwplayer\.js", re.I)
LINK = re.compile(r"""<(\w+)[^>]*?\s(?:src|href)\s*=\s*["']([^"'#]+)""", re.I)
LIVE = re.compile(r"live|direct|vivo|player|watch|stream|canli|diretta|embed|tv|bein|mubasher|direto|en-?ligne", re.I)
NOT_A_PAGE = re.compile(r"\.(png|jpe?g|gif|svg|css|js|ico|woff2?|webp|pdf|mp4|xml)(\?|$)", re.I)
# Hôtes communs à tous les clients d'un hébergeur : les trouver sur un site ne prouve rien pour un flux précis.
SHARED_HOST = re.compile(r"^(\d+\.){3}\d+|^(cdn|live|stream|edge|hls|video|media|www|play|player|tv|s|v|cdnlive)?\d*\.[^.]+\.\w+(:\d+)?$|amazonaws|googleapis|githubusercontent|jmp2\.uk|dacast|castr|wowza\.com|brightcove|uplynk|getpublica")
SOCIAL = re.compile(r"(^|\.)(facebook|youtube|twitter|x|instagram|google|tiktok|whatsapp|linkedin)\.com$")


def address(base, target):
    """Adresse complète d'un lien, ou une chaîne vide s'il est mal écrit : une seule page fautive ne doit pas arrêter le robot."""
    try:
        url = urljoin(base, html.unescape(target.strip()))
        return url if usable(url) else ""
    except ValueError:
        return ""


def links(base, text):
    """Lecteurs intégrés, pages « direct » du même site, puis scripts du même site."""
    frames, pages = [], []
    domain = registrable(urlparse(base).hostname or "")
    scripts = [address(base, target) for target in SCRIPT.findall(text) if not LIBRARY.search(target)]
    scripts = [url for url in scripts if url and registrable(urlparse(url).hostname) == domain]
    for tag, target in LINK.findall(text):
        url = address(base, target)
        host = urlparse(url).hostname or ""
        if not url or NOT_A_PAGE.search(url) or not LIVE.search(target) or SOCIAL.search(host):
            continue
        if tag.lower() == "iframe":
            frames.append(url)
        elif host == urlparse(base).hostname:
            pages.append(url)
    return frames, pages, scripts[:MAX_SCRIPTS_PER_PAGE]


async def official_page(session, stream, website, own_host=False, shared_folder=False):
    """Page du site officiel (ou de son lecteur) qui contient l'adresse du flux, sinon une chaîne vide.

    shared_folder : le dossier sert plusieurs chaînes, il faut alors trouver l'adresse complète.
    own_host : l'hébergeur a donné à la chaîne un nom d'hôte pour elle seule, le trouver sur son site suffit.
    """
    address = re.sub(r"^https?://|\?.*$", "", stream)
    folder = address.rpartition("/")[0]
    wanted = folder + "/" if "/" in folder and not shared_folder else address
    if own_host:
        wanted = "//" + address.partition("/")[0] + "/"
    queue, seen = [website], set()
    while queue and len(seen) < MAX_PAGES_PER_SITE:
        page = queue.pop(0)
        if page in seen:
            continue
        seen.add(page)
        try:
            base, text = await read(session, page, BROWSER, MAX_PAGE, PAGE_TIMEOUT)
        except (Refused, aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            if page == website:
                return ""
            continue
        text = text.replace("\\/", "/").replace("\\u002F", "/").replace("%2F", "/").replace("%3A", ":").replace("&amp;", "&")
        if wanted in text:
            return page
        frames, pages, scripts = links(base, text)
        # Les scripts passent après les pages : ils sont nombreux et le plus souvent sans rapport.
        queue = frames + queue + (pages[:MAX_PAGES_PER_SITE // 2] if page == website else []) + scripts
    return ""


async def discover(session, candidates, users, state, today, minutes=0):
    """Essaie quelques centaines de flux sans preuve par passage : le catalogue s'enrichit sans dépasser le temps imparti.

    users : chaînes servies par chaque hôte et par chaque dossier, toutes listes confondues.
    minutes : recherche complète, qui reprend aussi les flux déjà essayés, pendant cette durée au plus.
    """
    limit = (today - datetime.timedelta(days=RETRY_DAYS)).isoformat()
    waiting = candidates if minutes else [(s, site) for s, site in candidates if state.tried.get(key(s.url), "") < limit][:DISCOVERY_PER_RUN]
    slots = asyncio.Semaphore(PARALLEL_SITES)
    deadline = time.monotonic() + (minutes * 60 or DISCOVERY_SECONDS)

    async def one(stream, website):
        async with slots:
            if time.monotonic() > deadline:
                return
            host = urlparse(stream.url).netloc
            own_host = len(users[host]) == 1 and not SHARED_HOST.search(host)
            try:
                page = await official_page(session, stream.url, website, own_host, len(users[folder(stream.url)]) > 1) if await health(session, stream.url) == "ok" else ""
            except Exception as error:
                print(f"Site ignoré : {website} ({type(error).__name__}: {error})")
                page = ""
            state.tried[key(stream.url)] = today.isoformat()
            if page:
                state.proofs[stream.url] = page

    await asyncio.gather(*(one(*item) for item in waiting))
    print(f"Recherche : {len(waiting)} flux essayés, {sum(s.url in state.proofs for s, _ in waiting)} nouvelles preuves")


# --- Assemblage --------------------------------------------------------------------------------------------------------

def genre(channel):
    kinds = channel["categories"].split(";")
    return next((label for name, label in THEMES if name in kinds), "Généraliste")


def survives(url, verdict, verified, state):
    """Garde ou retire un flux d'après son test et ses échecs précédents."""
    if verdict == "ok":
        state.failures.pop(url, None)
        return True
    if not verified:
        return False
    # Vérifié au Mali mais refusé au robot, installé hors d'Afrique : le refus vise le robot, pas les téléspectateurs.
    if verdict == "refus":
        return True
    state.failures[url] = state.failures.get(url, 0) + 1
    return state.failures[url] < FAILURES_BEFORE_REMOVAL[verdict]


def folder(url):
    return url.partition("?")[0].rpartition("/")[0]


def dead_folders(mali):
    """Dossiers dont aucune adresse n'a répondu au Mali : les autres qualités de la même chaîne n'y répondront pas non plus."""
    return {folder(url) for url, row in mali.items() if row["repond"] != "oui"} - {folder(url) for url, row in mali.items() if row["repond"] == "oui"}


def assign_numbers(items, state):
    """Un numéro attribué ne change plus, même si la chaîne disparaît puis revient."""
    taken = set(state.numbers.values())
    for item in items:
        if item["id"] in state.numbers:
            continue
        first, last = CATEGORIES[item["category"]]
        number = next((n for n in range(first, last + 1) if n not in taken), None)
        if number is None:
            number = max([OVERFLOW - 1, *(n for n in taken if n >= OVERFLOW)]) + 1
        taken.add(number)
        state.numbers[item["id"]] = number


def build(streams, tables, state):
    channels = {c["id"]: c for c in tables["channels"]}
    feeds = {(f["channel"], f["id"]): f for f in tables["feeds"]}
    languages = {"fre": "French", **{l["code"]: l["name"] for l in tables["languages"]}}
    logos = {}
    for logo in tables["logos"]:
        if logo["in_use"] == "TRUE" and logo["format"] in ("PNG", "JPEG", "WebP") and logo["url"].startswith("https"):
            logos.setdefault(logo["channel"], logo["url"])

    grouped = defaultdict(list)
    for stream in streams:
        grouped[stream.channel, stream.feed].append(stream)
    # Free-TV ne précise pas la version de la chaîne : ses flux servent de secours à la version principale.
    for channel_id, feed_id in [k for k in grouped if not k[1]]:
        others = [k for k in grouped if k[0] == channel_id and k[1]]
        main = next((k for k in others if feeds.get(k, {}).get("is_main") == "TRUE"), others[0] if others else None)
        if main:
            grouped[main] += grouped.pop((channel_id, feed_id))

    versions = Counter(channel_id for channel_id, _ in grouped)
    items = []
    for (channel_id, feed_id), found in grouped.items():
        channel, feed = channels[channel_id], feeds.get((channel_id, feed_id), {})
        found.sort(key=lambda s: (s.proof == "revue", s.part_time, -s.height, not s.url.startswith("https"), s.url))
        urls = list(dict.fromkeys(s.url for s in found))[:3]
        main = feed.get("is_main", "TRUE") == "TRUE" or versions[channel_id] == 1
        spoken = [languages.get(code, code) for code in feed.get("languages", "").split(";") if code]
        name = re.sub(r"\s+", " ", channel["name"] if main else f'{channel["name"]} {feed.get("name") or feed_id}').strip()
        items.append({
            "id": f"{channel_id}@{feed_id}", "name": name,
            "category": "Mali & Afrique" if channel["country"] in AFRICA else genre(channel), "genre": genre(channel),
            "url": urls[0], "backups": urls[1:], "tvgId": channel_id, "logo": logos.get(channel_id),
            "country": channel["country"], "language": ", ".join(spoken) or None, "quality": f"{found[0].height}p" if found[0].height else None,
        })

    order = list(CATEGORIES)
    items.sort(key=lambda i: (
        order.index(i["category"]), AFRICA.index(i["country"]) if i["country"] in AFRICA else 0, fold(i["name"]), i["id"],
    ))
    kept, names, used = [], set(), set()
    for item in items:
        name = (fold(item["name"]) or item["name"], item["country"])
        if name in names or item["url"] in used:
            continue
        names.add(name)
        used.add(item["url"])
        kept.append(item)
    assign_numbers(kept, state)
    kept.sort(key=lambda i: (order.index(i["category"]), state.numbers[i["id"]]))
    return [{"number": state.numbers[i["id"]], **{k: v for k, v in i.items() if v}} for i in kept]


def write(items, now):
    counts = Counter(i["category"] for i in items)
    categories = [{"id": name, "name": name, "count": counts[name]} for name in CATEGORIES if counts[name]]
    head = {
        "version": 1, "updated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "total": len(items),
        "legal_notice": {"fr": LEGAL_NOTICE}, "categories": categories,
    }
    compact = [json.dumps(i, ensure_ascii=False, separators=(",", ":")) for i in items]
    CHANNELS_JSON.write_text(json.dumps(head, ensure_ascii=False)[:-1] + ',\n"channels":[\n' + ",\n".join(compact) + "\n]}\n", "utf-8")

    def quoted(value):
        return str(value or "").replace('"', "'")

    lines = ["#EXTM3U"]
    for i in items:
        lines.append(
            f'#EXTINF:-1 tvg-id="{quoted(i["tvgId"])}" tvg-chno="{i["number"]}" tvg-name="{quoted(i["name"])}" tvg-logo="{quoted(i.get("logo"))}" '
            f'tvg-country="{quoted(i.get("country"))}" tvg-language="{quoted(i.get("language"))}" group-title="{quoted(i["category"])}",{i["name"]}'
        )
        lines.append(i["url"])
    PLAYLIST_M3U.write_text("\n".join(lines) + "\n", "utf-8")


async def main(test, minutes=0):
    started, now = time.monotonic(), datetime.datetime.now(datetime.timezone.utc)
    state = State.load()
    with VERIFICATION.open(encoding="utf-8") as f:
        mali = {row["flux"]: row for row in csv.DictReader(f)}
    dead = dead_folders(mali)
    connector = aiohttp.TCPConnector(limit=0, ttl_dns_cache=600)
    async with aiohttp.ClientSession(connector=connector, trust_env=True) as session:
        async def download(url):
            async with session.get(url, headers={"User-Agent": USER_AGENT}, timeout=aiohttp.ClientTimeout(total=120)) as response:
                response.raise_for_status()
                return await response.read()

        streams, tables, free_tv = await asyncio.gather(download(IPTV_ORG_STREAMS), download(IPTV_ORG_DATABASE), download(FREE_TV))
        tables = database(tables)
        channels = {c["id"]: c for c in tables["channels"]}
        blocked = {b["channel"] for b in tables["blocklist"]}
        found = [*iptv_org_streams(streams), *free_tv_streams(free_tv.decode("utf-8", "replace"), channels)]

        proven, candidates, seen = [], [], set()
        for stream in found:
            channel = channels.get(stream.channel)
            if not channel or stream.channel in blocked or not allowed(channel) or not usable(stream.url) or stream.url in seen:
                continue
            seen.add(stream.url)
            tested = mali.get(stream.url)
            # Un flux qui ne répond pas au Mali n'a pas sa place ici, même s'il répond au robot.
            if (tested and tested["repond"] != "oui") or (not tested and (stream.geo_blocked or folder(stream.url) in dead)):
                continue
            page = (tested or {}).get("page officielle") or state.proofs.get(stream.url, "")
            stream.proof = evidence(channel, urlparse(stream.url).hostname, page)
            if stream.proof:
                proven.append(stream)
            elif channel["website"] and registrable(urlparse(stream.url).hostname) not in SANCTIONED_DOMAINS:
                candidates.append((stream, channel["website"]))
        print(f"{len(found)} flux lus, {len(proven)} avec preuve, {len(candidates)} sans preuve")

        if test:
            verdicts = await check(session, [s.url for s in proven])
            print("Tests :", dict(Counter(verdicts.values())))
            answers = sum(verdict in ("ok", "refus") for verdict in verdicts.values())
            if answers < len(proven) * MIN_ANSWERS:
                sys.exit(f"Seulement {answers} flux sur {len(proven)} répondent : rien n'est publié.")
            alive = [s for s in proven if survives(s.url, verdicts[s.url], s.url in mali, state)]
            africa_first = sorted(candidates, key=lambda c: channels[c[0].channel]["country"] not in AFRICA)
            users = defaultdict(set)
            for stream in found:
                users[urlparse(stream.url).netloc].add(stream.channel)
                users[folder(stream.url)].add(stream.channel)
            await discover(session, africa_first, users, state, now.date(), minutes)
        else:
            alive = [s for s in proven if s.url in mali]

    present = {s.url for s in proven}
    state.failures = {url: count for url, count in state.failures.items() if url in present}
    state.proofs = {url: page for url, page in state.proofs.items() if url in seen}
    forgotten = (now - datetime.timedelta(days=3 * RETRY_DAYS)).date().isoformat()
    state.tried = {k: day for k, day in state.tried.items() if day > forgotten}
    items = build(alive, tables, state)
    previous = json.loads(CHANNELS_JSON.read_text("utf-8"))["total"] if CHANNELS_JSON.exists() else 0
    if not items or len(items) < previous * MIN_SHARE:
        sys.exit(f"Seulement {len(items)} chaînes contre {previous} au passage précédent : rien n'est publié.")
    write(items, now)
    state.save()
    print(f"{len(items)} chaînes publiées en {time.monotonic() - started:.0f} s :", dict(Counter(i["category"] for i in items)))


if __name__ == "__main__":
    options = argparse.ArgumentParser(description="Met à jour channels.json et playlist.m3u.")
    options.add_argument("--sans-test", action="store_true", help="publie les seuls flux vérifiés au Mali, sans les tester")
    options.add_argument("--recherche", type=int, default=0, metavar="MINUTES", help="cherche une preuve pour tous les flux, pendant cette durée au plus")
    chosen = options.parse_args()
    asyncio.run(main(test=not chosen.sans_test, minutes=chosen.recherche))
