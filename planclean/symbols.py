"""The symbol types the tool knows about and their default blocks."""
# key: (label shown to the user, default block in your library, turned toward the wall?)
SYMBOL_TYPES = {
    "outlet":         ("Outlet (standard, GFI, WP)",          "standard_outlet", True),
    "switched_outlet": ("Switched outlet (half-hot)",          "standard_switched_outlet", True),
    "outlet_240":     ("220V / 240V outlet",                   "standard_240v", True),
    "switch":         ("Switch (single or 3-way)",            "standard_switch", True),
    "dimmer":         ("Dimmer switch",                        "standard_dimmerswitch_lisp", True),
    "ceiling_light":  ("Ceiling light",                        "standard_ceiling_light_prewire", False),
    "wall_light":     ("Wall light / sconce",                  "standard_wall_light", True),
    "recessed_can":   ("Recessed can",                         "standard_recessed", False),
    "pendant":        ("Pendant light",                        "standard_ceiling_light_prewire", False),
    "disk_light":     ("Disk light",                           "standard_disk_light", False),
    "fan":            ("Ceiling fan",                          "standard_fan", False),
    "exhaust_fan":    ("Exhaust fan",                          "standard_exhaust", False),
    "smoke":          ("Smoke detector",                       "smoke_detector", False),
    "co_smoke":       ("Smoke / CO detector",                  "smoke_co", False),
    "ceiling_outlet": ("Ceiling outlet (garage door etc.)",   "standard_outlet", False),
    "floor_outlet":   ("Floor outlet",                         "standard_floor_outlet_lisp", False),
    "flood_light":    ("Flood light",                          "flood_light_lisp", True),
    "remove":         ("Remove it (don't replace)",            "", False),
}
ORIENTED = {k for k, v in SYMBOL_TYPES.items() if v[2]}
LIGHTS = {"ceiling_light", "wall_light"}

def label(cls):
    return SYMBOL_TYPES.get(cls, (cls,))[0]

PEN_ROLES = {
    "wall": "Walls",
    "opening": "Doors, windows, fixtures",
    "casework": "Cabinets, stairs",
    "electrical": "Electrical (symbols, wiring, notes)",
    "misc": "Other linework (keep)",
    "remove": "Remove",
}
