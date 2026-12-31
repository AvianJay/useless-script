# ☯️ Bazi — BaZi Chart 娛樂

Give me your birth date and I'll cast your BaZi (Four Pillars of Destiny) chart: pillars, five elements, Ten Gods and luck cycles. Street-corner fortune tellers would call it professional (probably). It's purely for fun, so your life choices are still on you owo

| Command | Description |
| --- | --- |
| `/bazi <year> <month> <day> [hour] [gender] [public]` | Cast a BaZi chart from your birth date and time |

## Options

| Option | Details |
| --- | --- |
| `year` | Gregorian birth date: 1900-01-31 through 2099-12-31 |
| `month` | Birth month, 1–12 |
| `day` | Birth day, 1–31; dates that don't exist (like Feb 30) are rejected |
| `hour` | Birth hour, 24-hour clock 0–23; leave it out and you get three pillars (year, month, day) only |
| `gender` | Male / Female, which decides whether the luck cycles run forward or backward; defaults to male |
| `public` | Whether to show the result to everyone; by default only you can see it |

You can cast one chart every 10 seconds.

## What you get

- **Basics**: Gregorian date, lunar date, gender, zodiac animal, birth hour
- **Four pillars (three without an hour)**: the stem-branch pair and Ten God of each pillar
- **Five elements**: how much Metal, Wood, Water, Fire and Earth you have (hidden stems count as 0.5)
- **Day Master analysis**: seasonal strength, root count, supporting stems, and a final call of strong, balanced or weak
- **Favorable and unfavorable elements**: derived from that strength call

Three longer parts start out collapsed. Click a heading to open it:

- **Pillar details**: heavenly stem, earthly branch, hidden stems, sub-stars, and symbolic stars such as Peach Blossom, Travelling Horse, Academic Star and Nobleman
- **Ten Gods notes**: what each Ten God in your chart stands for
- **Luck cycles**: 8 cycles of 10 years each

The chart is always written in Chinese astrology terms and isn't translated to your Discord language.

## How accurate is it?

It's a simplified, code-generated chart, so a few caveats:

- Solar terms use fixed approximate dates (for example, the Start of Spring is always treated as Feb 4). If you were born within a day or two of a solar term, your year or month pillar may differ from a professional almanac.
- 23:00 counts as the Zi hour of the same day; the day doesn't roll over.
- The starting age of luck cycles is simplified: born on the 1st–15th of a month starts at 3, the 16th or later starts at 6.
- Your input time is used as-is, with no true solar time or time zone correction.

> **Heads up:** treat it as entertainment and a conversation starter. Please don't use it to decide on a breakup or going all in (´・ω・`)
