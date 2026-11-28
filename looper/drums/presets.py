"""Built-in grooves. Each has a one-bar fill (F key).

16th-note grooves use 4 characters per beat; shuffles and 12/8 use 3
(triplets). See pattern.py for the notation.
"""

from __future__ import annotations

from .pattern import Pattern, make_pattern

TOM_FILL = {                        # 2 beats of groove, then down the toms
    "hat":     "x.x.x.x.........",
    "kick":    "X.......X.......",
    "snare":   "....X...........",
    "tom_hi":  "........XX......",
    "tom_mid": "..........XXX...",
    "tom_lo":  ".............XXX",
}

PRESETS: tuple[Pattern, ...] = (
    make_pattern("rock8", "Rock 8ths", {
        "hat":   "x.x.x.x.x.x.x.x.",
        "kick":  "X.......X.x.....",
        "snare": "....X.......X...",
    }, TOM_FILL),
    make_pattern("rock16", "Rock 16ths", {
        "hat":   "xoxoxoxoxoxoxoxo",
        "kick":  "X.....x.X.x.....",
        "snare": "....X.......X...",
    }, {
        "hat":   "xoxoxoxo........",
        "kick":  "X.....x.X.......",
        "snare": "....X...oxoxxXXX",
    }),
    make_pattern("pop", "Pop", {
        "hat":   "x.x.x.x.x.x.x.x.",
        "kick":  "X.....x.X....... | X.....x.X.....x.",
        "snare": "....X.......X...",
        "clap":  "....o.......o...",
    }, {
        "hat":   "x.x.x.x.x.x.....",
        "kick":  "X.....x.X.......",
        "snare": "....X.......X.XX",
        "clap":  "....o.......o...",
    }),
    make_pattern("halftime", "Half-time", {
        "hat":   "x.x.x.x.x.x.x.x.",
        "kick":  "X.....x.....x...",
        "snare": "........X.......",
    }, {
        "hat":   "x.x.x.x.........",
        "kick":  "X.....x.........",
        "snare": "........X.o.x.XX",
        "tom_lo": "...........X....",
    }),
    make_pattern("disco", "Disco", {
        "kick":     "X...X...X...X...",
        "hat":      "x...x...x...x...",
        "open_hat": "..x...x...x...x.",
        "clap":     "....X.......X...",
    }, {
        "kick":  "X...X...X...X...",
        "hat":   "x...x...........",
        "clap":  "....X...........",
        "snare": "........xxxxXXXX",
    }),
    make_pattern("funk", "Funk", {
        "hat":   "xoxoxoxoxoXoxoxo",
        "kick":  "X.x...x...X..x..",
        "snare": "....X..o.o..X..o",
    }, {
        "hat":   "xoxoxoxo........",
        "kick":  "X.x...x...X.....",
        "snare": "....X..o.oxoXxXX",
    }),
    make_pattern("shuffle", "Blues shuffle", {
        "hat":   "x.xx.xx.xx.x",
        "kick":  "X.....X.....",
        "snare": "...X.....X..",
    }, {
        "hat":   "x.xx.x......",
        "kick":  "X.....X.....",
        "snare": "...X..xxx...",
        "tom_mid": ".........xx.",
        "tom_lo": "...........X",
    }, steps_per_beat=3),
    make_pattern("slowblues", "Slow blues 12/8", {
        "hat":   "Xooxooxooxoo",
        "kick":  "X.....X....x",
        "snare": "...X.....X..",
    }, {
        "hat":   "Xooxoo......",
        "kick":  "X.....X.....",
        "snare": "...X..oxxxXX",
    }, steps_per_beat=3),
    make_pattern("hiphop", "Hip-hop (swung)", {
        "hat":   "x.x.x.x.x.x.x.x.",
        "kick":  "X......X..X.....",
        "snare": "....X.......X...",
    }, {
        "hat":   "x.x.x.x.x.x.....",
        "kick":  "X......X..X.....",
        "snare": "....X.......X.x.",
        "clap":  "..............X.",
    }, swing=0.5),
    make_pattern("onedrop", "Reggae one-drop", {
        "hat":   "x.x.x.x.x.x.x.x.",
        "kick":  "........X.......",
        "rim":   "........X.......",
    }, {
        "hat":   "x.x.x.x.........",
        "kick":  "........X.......",
        "rim":   "........X.......",
        "tom_hi": "..........X.X...",
        "tom_lo": "..............XX",
    }, swing=0.35),
    make_pattern("bossa", "Bossa nova", {
        "hat":   "o.o.o.o.o.o.o.o.",
        "kick":  "X..xX..xX..xX..x",
        "rim":   "x..x..x...x..x.. | ..x..x...x......",
    }, {
        "hat":   "o.o.o.o.........",
        "kick":  "X..xX..xX..xX..x",
        "rim":   "x..x..x.........",
        "tom_hi": "........x.x.....",
        "tom_lo": "............x.x.",
    }),
    make_pattern("metal", "Metal double kick", {
        "kick":  "xxxxxxxxxxxxxxxx",
        "snare": "....X.......X...",
        "ride":  "X...x...x...x...",
    }, {
        "kick":  "xxxxxxxx........",
        "snare": "....X...XXXX....",
        "tom_hi": "............XX..",
        "tom_lo": "..............XX",
    }),
    make_pattern("waltz", "Waltz (3/4)", {
        "kick":  "X...........",
        "hat":   "x.x.x.x.x.x.",
        "rim":   "....x...x...",
    }, {
        "kick":  "X...........",
        "hat":   "x.x.........",
        "snare": "....x.xxXXXX",
    }, beats_per_bar=3),
)

BY_KEY = {p.key: p for p in PRESETS}
DEFAULT_KEY = "rock8"


def get(key: str | None) -> Pattern:
    return BY_KEY.get(key or "", BY_KEY[DEFAULT_KEY])
