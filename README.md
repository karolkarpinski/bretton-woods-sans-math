# Bretton Woods Sans Math

A mathy font to match the World Bank's look and feel.

Bretton Woods Sans Math is an OpenType maths font in **Light** and **ExtraLight**. It is for formulas set next to
Open Sans, the clean humanist sans-serif seen across World Bank Group reports, briefs and factsheets. Open Sans has
no maths font of its own. Its closest relative, Noto Sans Math (Noto Sans is a re-engineered Open Sans), exists only
in Regular, which looks heavy beside light body text. This project fills that gap.

The name nods to the 1944 Bretton Woods conference, where the World Bank and the IMF were founded.

> **Unofficial.** This is a personal project. It is not affiliated with, produced by or endorsed by the World Bank
> Group, and it is not part of any official World Bank brand or template.

![Specimen: two development-economics formulas at actual size and enlarged, in Regular, Light and ExtraLight](images/specimen-formulas.png)

![Specimen: fractions, radicals, delimiters and big operators in the three weights](images/specimen-structures.png)

The full specimen, with braces, arrows, matrices, Greek, accents and alphabets, is in [`specimen.pdf`](specimen.pdf).

## Weights

| Style | File | `usWeightClass` |
|---|---|---|
| ExtraLight | `fonts/BrettonWoodsSansMath-ExtraLight.otf` | 200 |
| Light | `fonts/BrettonWoodsSansMath-Light.otf` | 300 |
| Regular | use [Noto Sans Math](https://github.com/notofonts/math) itself | 400 |

Light is the one to use beside body text at 9–11 pt. ExtraLight works for large display formulas; at text size it
gets faint.

## Using it

The fonts carry a full OpenType `MATH` table, so they work with `unicode-math` in LuaLaTeX or XeLaTeX, and in any
other software that reads OpenType maths fonts.

```latex
% !TEX program = lualatex
\usepackage{unicode-math}
\setmainfont{Open Sans Light}
\setmathfont{BrettonWoodsSansMath-Light.otf}[Path=fonts/]
```

**Closest match to Open Sans.** Take the letters, digits and Greek from Open Sans itself, and everything else
(operators, ∑, ∫, radicals, braces, delimiters) from Bretton Woods Sans Math at the same weight:

```latex
\setmathfont{BrettonWoodsSansMath-Light.otf}[Path=fonts/]
\setmathfont{OpenSans-Light.ttf}[Path=sources/open-sans/,range={up/{latin,Latin,num,greek,Greek}}]
\setmathfont{OpenSans-LightItalic.ttf}[Path=sources/open-sans/,range={it/{latin,Latin,greek,Greek}->up}]
```

This gives Open Sans's two-storey *g* and narrower Greek capitals. Noto Sans has a one-storey *g*; otherwise the two
families share metrics and proportions. Open Sans has no straight-stroke ϕ (U+03D5), so write `\varphi` in this
set-up.

## How it is made

`build_light_math.py` starts from Noto Sans Math Regular and keeps its glyph set, spacing, `MATH` constants, size
variants and assemblies.

- **Letters, digits, Greek and basic operators** that Noto Sans Math shares with Noto Sans are replaced by the
  *designed* Light and ExtraLight outlines of Noto Sans and Noto Sans Italic. Top-accent positions and italic
  corrections follow the new outlines.
- **Script-size variants** (`ssty`) are rebuilt with the same stem boost the Regular font uses.
- **About 4,000 maths-only glyphs** (∑, ∫, arrows, relations, radicals, braces, delimiter pieces and so on) are
  thinned algorithmically by the measured stem difference between Noto Sans Regular and the lighter weight. The
  pieces of extensible delimiters keep their joins, so tall braces and brackets assemble without seams.
- **Rule thicknesses** in the `MATH` table (fraction bars, radicals, over- and underbars) are scaled to match.
- **Bold alphabets** (`\symbf` and friends) stay bold on purpose.

The build is deterministic: the same sources give byte-identical fonts.

### Known limitations

- The maths-only glyphs are thinned by algorithm, not drawn by a type designer. At formula sizes they look
  consistent; under a loupe a few curves are less refined than the designed letters.
- Tall radicals show a small step where the bar meets the vertical stroke. This comes from Noto Sans Math Regular,
  which has the same step.
- There is no Regular, Medium or Bold: for Regular, use Noto Sans Math.

## Building

Needs Python 3.9 or later, with fontTools, skia-pathops and NumPy:

```sh
python3 -m venv .venv
.venv/bin/pip install fonttools skia-pathops numpy
.venv/bin/python build_light_math.py      # one to two minutes; writes fonts/, OFL.txt and build_report.json
lualatex specimen.tex                     # rebuild the specimen
```

## Repository layout

```
fonts/                        the two fonts
sources/noto-sans-math/       Noto Sans Math Regular, the base font
sources/noto-sans/            Noto Sans ExtraLight, Light and Regular, with italics: the designed letter outlines
sources/open-sans/            Open Sans, used for the specimen's body text and in the example above
build_light_math.py           the build
specimen.tex / specimen.pdf   the specimen
```

## Licence

The fonts are licensed under the [SIL Open Font License 1.1](OFL.txt), like the Noto and Open Sans fonts they are
built from (none of them has a Reserved Font Name). Bretton Woods Sans Math is a Modified Version of Noto Sans Math
and Noto Sans by the Noto Project Authors. It is not a Noto font. Noto is a trademark of Google LLC. The fonts in
`sources/` keep their own OFL files.
