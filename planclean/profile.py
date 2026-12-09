"""Builder profiles (how one builder draws) and app settings (your blocks)."""
from __future__ import annotations
import base64, json, os, re, uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
import numpy as np, cv2

DEFAULT_ROOMS = {
    "FAMILY RM.": "FAMILY ROOM", "FAMILY ROOM": "FAMILY ROOM", "GREAT RM.": "GREAT ROOM", "GREAT ROOM": "GREAT ROOM",
    "LIVING": "LIVING ROOM", "LIVING RM.": "LIVING ROOM", "DINING": "DINING", "KITCHEN": "KITCHEN", "NOOK": "NOOK",
    "PANTRY": "PANTRY", "PDR.": "POWDER", "POWDER": "POWDER", "MUD": "MUD ROOM", "MUD RM.": "MUD ROOM",
    "FOYER": "FOYER", "ENTRY": "ENTRY", "STUDY": "STUDY", "OFFICE": "OFFICE", "DEN": "DEN", "FLEX": "FLEX",
    "PORCH": "PORCH", "COVERED PATIO": "COVERED PATIO", "COVERED PORCH": "COVERED PORCH", "PATIO": "PATIO", "DECK": "DECK",
    "TANDEM": "TANDEM", "GARAGE": "GARAGE", "GARAGE (2)": "2 CAR GARAGE", "GARAGE (3)": "3 CAR GARAGE",
    "MAIN BEDROOM": "MAIN BEDROOM", "OWNER'S SUITE": "OWNER'S SUITE", "BEDROOM": "BEDROOM",
    "BEDROOM 2": "BEDROOM 2", "BEDROOM 3": "BEDROOM 3", "BEDROOM 4": "BEDROOM 4", "BEDROOM 5": "BEDROOM 5",
    "M. BATH": "MAIN BATH", "MAIN BATH": "MAIN BATH", "BATH": "BATH", "BATH 2": "BATH 2", "BATH 3": "BATH 3",
    "W.I.C.": "W.I.C.", "LAUNDRY": "LAUNDRY", "UTILITY": "UTILITY", "LOFT": "LOFT", "GAMEROOM": "GAME ROOM",
    "MECH.": "MECH.", "REC ROOM": "REC ROOM", "STORAGE": "STORAGE",
    "GATHERING ROOM": "GATHERING ROOM", "GATHERING": "GATHERING ROOM", "CAFE": "CAFE", "OWNER'S BATH": "OWNER'S BATH",
    "OWNER'S BEDROOM": "OWNER'S BEDROOM", "DINING ROOM": "DINING", "BREAKFAST": "BREAKFAST", "LIBRARY": "LIBRARY",
    "HALLWAY": "HALLWAY", "HALL": "HALL", "M. BEDROOM": "MAIN BEDROOM",
}
DEFAULT_DROP = [r"^GFI$", r"^WP/?GFI$", r"^WP$", r"^DISK$", r"^220V?$", r"^CLG\.?$", r"^PENDANTS?$",
                r"^CO/SD\.?$", r"^SD/CO\.?$", r"^SD$", r"^\d{4} ?SR[O0]$", r"^E-?PANEL$", r"^EMER\.?$", r"^DISCONNECT$"]
NOTE_WORDS = {"ABV": "ABOVE", "ABY": "ABOVE", "AB": "ABOVE", "BLW": "BELOW",
              "TOFAN": "TO FAN", "TOLIGHT": "TO LIGHT", "SFCI": "GFCI", "EY": "EV"}   # common misreads of the builder's short notes

def img_to_b64(img):
    ok, buf = cv2.imencode('.png', img.astype(np.uint8)); return base64.b64encode(buf.tobytes()).decode()

def b64_to_img(s):
    return cv2.imdecode(np.frombuffer(base64.b64decode(s), np.uint8), cv2.IMREAD_GRAYSCALE)

@dataclass
class SymbolExample:
    cls: str                 # symbol type key (see symbols.py)
    kind: str                # 'circle' | 'glyph' | 'scan'
    half: float              # half window size in points
    rotations: list          # 90 degree turns to try
    template: str            # base64 PNG at Profile.TEMPLATE_SCALE px/pt
    threshold: float = 0.6
    half_y: float = 0.0      # half window height when it isn't square (a skinny symbol); 0 = same as half
    learned: bool = False    # saved from the review (Change type / Looks right), not taught
    where: list = field(default_factory=list)   # [file, page, x, y] where it was taught (page points), to show it again
    context: str = ''        # base64 PNG of the sheet around it when taught: to see what it was from any plan
    cut: int = 0             # which version of the template cutting made its picture (see gui: re-cut from 'where')
    shrink: float = 1.0      # its sheet was printed this many times smaller than full size (read enlarged: half is in full-size points)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])

    def image(self):
        return b64_to_img(self.template).astype(np.float32)

@dataclass
class Profile:
    name: str
    inches_per_pt: float = 48 / 72          # 1/4" = 1'-0"
    pen_roles: dict = field(default_factory=dict)
    symbols: list = field(default_factory=list)
    not_used: list = field(default_factory=list)   # symbol types this builder never draws (skipped when teaching)
    room_names: dict = field(default_factory=lambda: dict(DEFAULT_ROOMS))
    drop_labels: list = field(default_factory=lambda: list(DEFAULT_DROP))
    wall_light_max_dist: float = 12.0       # points from a wall line
    room_text_min_size: float = 10.0        # text height in points
    dwg_block_map: dict = field(default_factory=dict)   # builder DWG block name -> symbol type
    dwg_layer_roles: dict = field(default_factory=dict) # builder DWG layer -> pen role
    pdf_layer_roles: dict = field(default_factory=dict) # builder PDF layer -> 'keep' | 'remove' (e.g. Pulte's A-FP-OPTION: optional items)
    # what LET's finished plan shows for this builder
    outlets: str = 'all'                    # 'all' | 'outside' (exterior and garage only) | 'none'
    detectors: bool = True                  # smoke and smoke/CO detectors
    exhaust_fans: bool = True
    disk_from_label: bool = True            # a ceiling light marked DISK becomes a disk light (False: ceiling light pre-wire)
    optional_items: bool = False            # True keeps symbols labelled OPT. right at them ('OPT. PRE-WIRE'); LET leaves options off
    print_factor: float = 1.0               # sheets printed this many times smaller than full size (Koelbel's 24x36 on letter: about 3.3)
    turns: dict = field(default_factory=dict)   # symbol type -> {'90': count, ...}: how far people turned it in review (learned)
    team_ready: bool = True                 # False: only the admin sees this builder (still being taught)
    TEMPLATE_SCALE = 6

    def turn_fix(self, cls):
        """The turn to give a symbol type on this builder's plans: when most of the ones people checked were turned
        the same way (at least twice), the app had it wrong for this builder."""
        c = self.turns.get(cls) or {}
        tot = sum(c.values())
        if not tot: return 0
        a, n = max(c.items(), key=lambda kv: kv[1])
        return int(a) if a != '0' and n >= 2 and n > tot / 2 else 0

    def learn_turns(self, symbols):
        for s in symbols:
            if s.cls == 'remove': continue
            a = str(int((getattr(s, 'fix', 0) + getattr(s, 'user_turn', 0)) % 360))
            self.turns.setdefault(s.cls, {}); self.turns[s.cls][a] = self.turns[s.cls].get(a, 0) + 1

    @staticmethod
    def load(path):
        d = json.loads(Path(path).read_text())
        d['symbols'] = [SymbolExample(**{k: v for k, v in s.items() if k in SymbolExample.__dataclass_fields__}) for s in d.get('symbols', [])]
        for ex in d['symbols']:
            if ex.cls == 'jbox': ex.cls = 'ceiling_light'     # the J-box type was retired
        if isinstance(d.get('room_names'), dict): d['room_names'] = {**DEFAULT_ROOMS, **d['room_names']}   # rooms added since it was made
        p = Profile(**{k: v for k, v in d.items() if k in Profile.__dataclass_fields__})
        return p

    def save(self, path):
        d = asdict(self)
        Path(path).write_text(json.dumps(d, indent=1))

    def compiled_drop(self):
        return [re.compile(p) for p in self.drop_labels]

def team_ready(path):
    """Whether a builder file is marked Ready for the team (builders made before the checkbox are)."""
    try: return bool(json.loads(Path(path).read_text()).get('team_ready', True))
    except Exception: return True

def safe_name(name):
    return re.sub(r'[^A-Za-z0-9_. -]+', '_', name).strip() or 'builder'

def config_dir():
    if os.name == 'nt':
        base = Path(os.environ.get('APPDATA', Path.home()))
    elif os.uname().sysname == 'Darwin':
        base = Path.home() / 'Library' / 'Application Support'
    else:
        base = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
    d = base / 'PlanCleanup'; d.mkdir(parents=True, exist_ok=True); return d

# what the admin sets once for the whole team (Team Settings.json in the team folder)
TEAM_KEYS = ('master_template', 'block_library', 'block_map', 'text_height_room', 'text_height_note', 'text_height_title',
             'text_style', 'text_layer', 'symbol_layer')

@dataclass
class Settings:
    profiles_folder: str = ""      # shared folder (Dropbox / network drive) for builder profiles
    block_library: str = ""        # DWG or DXF that holds your blocks
    block_map: dict = field(default_factory=dict)   # symbol type -> your block name (overrides defaults)
    oda_path: str = ""             # ODA File Converter executable (auto-detected when empty)
    text_height_room: float = 5.0  # inches
    text_height_note: float = 3.0
    text_height_title: float = 9.0  # the sheet / option title
    text_style: str = "Notes"      # Arial
    text_layer: str = "$RoomNames" # room names and kept notes
    symbol_layer: str = "$Standard"
    master_template: str = ""      # your MASTER FILE TEMPLATE; new plans start from it
    team_folder: str = ""          # the shared OneDrive folder: Builders, Team Settings.json, Updates, Reports
    settings_version: int = 4

    @staticmethod
    def load():
        f = config_dir() / 'settings.json'
        if f.exists():
            d = json.loads(f.read_text())
            if d.get('settings_version', 1) < 3:
                # earlier versions had other defaults; your standard is 5" Notes (white) on $Circuits
                d.pop('text_height_room', None); d.pop('text_height_note', None)
                d['settings_version'] = 3
            if d.get('settings_version', 1) < 4:
                if d.get('text_layer') == '$Circuits': d['text_layer'] = '$RoomNames'     # your text layer
                d['settings_version'] = 4
            s = Settings(**{k: v for k, v in d.items() if k in Settings.__dataclass_fields__})
        else:
            s = Settings(profiles_folder=str(config_dir() / 'profiles'))
        s.load_team()
        return s

    def save(self):
        (config_dir() / 'settings.json').write_text(json.dumps(asdict(self), indent=1))
        if self.team_dir() and self.is_admin(): self.save_team()

    # ---- the team: one shared folder everyone syncs; one computer (the admin's) teaches and publishes
    def team_dir(self):
        if not self.team_folder: return None
        d = Path(self.team_folder)
        return d if d.is_dir() else None

    def is_admin(self):
        """Teaching, builder changes and publishing. On your own (no team folder) you're the admin."""
        return not self.team_folder or (config_dir() / 'admin.key').exists()

    @staticmethod
    def make_admin():
        (config_dir() / 'admin.key').write_text('This computer teaches builders and publishes updates for the team.\n')

    def team_file(self):
        d = self.team_dir(); return d / 'Team Settings.json' if d else None

    def _rel(self, path):
        """A path inside the team folder is stored relative to it: everyone's OneDrive sits somewhere else."""
        d = self.team_dir()
        if not path or not d: return path
        try: return Path(path).resolve().relative_to(d.resolve()).as_posix()
        except ValueError: return path

    def _abs(self, path):
        d = self.team_dir()
        if not path or not d or Path(path).is_absolute(): return path
        return str(d / path)

    def save_team(self):
        f = self.team_file()
        if not f: return
        d = {k: getattr(self, k) for k in TEAM_KEYS}
        d['master_template'] = self._rel(self.master_template); d['block_library'] = self._rel(self.block_library)
        f.write_text(json.dumps(d, indent=1))

    def load_team(self):
        """The admin's template, block library, blocks and text sizes, for everyone on the team."""
        f = self.team_file()
        if not f or not f.exists(): return False
        try: d = json.loads(f.read_text())
        except Exception: return False
        for k in TEAM_KEYS:
            if k in d: setattr(self, k, d[k])
        self.master_template = self._abs(self.master_template); self.block_library = self._abs(self.block_library)
        return True

    @staticmethod
    def find_team_folder():
        """A synced OneDrive / SharePoint folder named Plan Cleanup that the admin has set up (it holds Team Settings.json)."""
        home = Path.home(); roots = []
        for k in ('OneDriveCommercial', 'OneDrive', 'OneDriveConsumer'):
            if os.environ.get(k): roots.append(Path(os.environ[k]))
        roots += [d for d in home.glob('OneDrive*')] + [d for d in (home / 'Library' / 'CloudStorage').glob('OneDrive*')]
        roots += [d for d in home.iterdir() if d.is_dir() and ' - ' in d.name] if home.exists() else []   # SharePoint libraries: 'LET - Shared'
        seen = set()
        def walk(d, depth):
            if depth < 0 or d in seen: return None
            seen.add(d)
            if d.name.lower() == 'plan cleanup' and (d / 'Team Settings.json').exists(): return d
            try: subs = [e for e in os.scandir(d) if e.is_dir(follow_symlinks=False) and not e.name.startswith('.')]
            except OSError: return None
            for e in subs:
                r = walk(Path(e.path), depth - 1)
                if r: return r
            return None
        for r in roots:
            try: hit = walk(r, 3)
            except Exception: hit = None
            if hit: return str(hit)
        return None

    def team_sub(self, name):
        d = self.team_dir()
        if not d: return None
        p = d / name; p.mkdir(exist_ok=True); return p

    def profiles_dir(self):
        if self.team_dir(): return self.team_sub('Builders')
        d = Path(self.profiles_folder or (config_dir() / 'profiles')); d.mkdir(parents=True, exist_ok=True); return d

    def list_profiles(self):
        """The builders this person can use: an employee sees only the ones the admin marked Ready for the team."""
        fs = self.profiles_dir().glob('*.json')
        if self.team_dir() and not self.is_admin(): fs = [f for f in fs if team_ready(f)]
        return sorted(f.stem for f in fs)

    def profile_path(self, name):
        return self.profiles_dir() / (safe_name(name) + '.json')

    def block_for(self, cls):
        from .symbols import SYMBOL_TYPES
        return self.block_map.get(cls) or SYMBOL_TYPES.get(cls, ("", ""))[1]
