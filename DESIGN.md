# Lares: design

Replaces the Side A / Side B record-sleeve look (December 2026), which the owner found too themed.
UX structure and journeys: `docs/design/ux-brief.md`. Code: `src/lares/ui.py` (tokens, shell, signs),
`src/lares/today_page.py`, `src/lares/finance_page.py`, and the chat page's own CSS in `chat/app.py`.

## Direction: Wayfinding
THESIS: a calm sign system for one life. Like a good airport or Olympic pictogram system, every area of
life has its own colour and its own shape, so you know where you are before you read a word.
STORY: four jobs, four destinations, the same on every page; colour tells you which part of your life a
card is about; the day line tells you where you are in the day.
FIRST VIEWPORT: greeting and one plain sentence about what needs you, the day line, then "Needs you".
FORM: seed: none (Impeccable's direction roll was unavailable; chosen by the owner from three
directions: Wayfinding, Poster grid, The usual).
FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict,
DESIGN.md, and every shipping raster carrying its provenance (there are no rasters: every graphic is
inline SVG or CSS drawn by Lares code).

## Signs (area colour + shape; never colour alone)
| Area | Shape | Day text / fill | Evening |
|---|---|---|---|
| Money (Finance, Split) | square | #0A7A4A / #12A25F | #4CD69A |
| Health (Health, Fitness), and Ask | circle | #1D62D6 / #2F7BF0 | #7AB0FF |
| People (People, Wellbeing) | triangle | #C23A20 / #F0603F | #FF8F78 |
| Journal (Journal, Hobbies) | diamond | #6B3FD4 / #8A5CF0 | #B9A2FF |
| Everything else | hexagon | #4B5668 / #7A8599 | #A8B3C7 |

The brand mark is the four signs in a row. `ui.mark(area)` draws a sign, `ui.tile(area)` an
area-tinted icon tile; `.a-<area>` sets `--a` (text), `--af` (fill), `--as` (tint) for any element.

## Signature move: the day line
One line from morning start to lights out (the same clock that switches day and evening mode), with the
evening stretch hatched in journal violet and a dot for now. It is the only decorative element; its
`aria-label` states the time, how far through the day you are, and when evening and lights out come.

## Tokens
- Day: background #F5F6F8, cards #FFFFFF with a soft two-layer shadow, lines #E3E6EC, ink #101828,
  muted #566072, links #2847D8. Evening: #0C1020 / #141A2E / #252D45, ink #E8ECF5, muted #9CA6BA,
  no shadows. Every text colour is at least 4.5:1 and every sign fill at least 3:1 on its surfaces.
- Type: system UI for text; `ui-rounded` (SF Pro Rounded on Apple devices) for headings and the brand,
  which gives warmth without downloading a font. Tabular numbers everywhere.
- Shape: 14px card radius, fully round buttons, pills and fields. Primary buttons are ink-filled; one
  per area of the screen.
- Motion: only the day-line dot pops in; nothing moves with reduced motion on.

## Shell
- Mac: top bar with brand, Today / Money / Ask / Journal (current one lifted as a white pill, icon in
  its area colour), the "Ask or log" field, a day/evening switch and Settings.
- Phone (760px and narrower): brand, switch and Settings on top, the "Ask or log" field below, and a
  fixed bottom tab bar with the four destinations, clear of the home indicator.
- "Ask or log" sends nothing: Ask opens chat with the question after "#", Log opens the journal with
  the note filled in. The input has no name, so text can never reach a server in a query string.
- Sub-navigation is a pill row: Money shows Overview, Transactions, Budgets, Reports, Splits and "More"
  (Assets, Debts, Cards, Forecast); Journal shows Write, Check-in, Weekly reviews. On a phone the row
  scrolls sideways and More's items sit at its end.

## Rules
- No eyebrow labels above titles: the area sign and name sit in the meta line under the title.
- No side stripes, gradient text, emoji icons, or webfonts. The day line's fill is the only gradient.
- Dropdowns draw their own chevron in the muted colour (CSS gradients; pages allow no images).
- Personality lines (`ui.VOICE`) only in empty states, the momentum heading and the footer.
