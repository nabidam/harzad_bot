---
name: "Harzad Mini App"
description: "The Night Console — a dark navy media console for a Telegram bot, lit by one Signal Cyan voice."
colors:
  primary: "#3AE3FD"
  primary-active: "#8BEFFF"
  on-primary: "#051219"
  signal-wash: "#3AE3FD1F"
  signal-ring: "#3AE3FD66"
  page: "#05070F"
  bg: "#0A0D1E"
  bg-raised: "#0E1329"
  surface: "#141A35"
  surface-raised: "#1C2344"
  ink: "#F2EEE3"
  ink-muted: "#A7AED0"
  ink-faint: "#7C84B0"
  hairline: "#A7AED021"
  hairline-strong: "#A7AED047"
  danger: "#FF7D72"
  danger-wash: "#FF7D7221"
  danger-ink: "#2A0B07"
  success: "#4BE0A5"
  success-wash: "#4BE0A526"
  scrim: "#03050EA8"
  light-page: "#E8EAF2"
  light-bg: "#F3F4F9"
  light-bg-raised: "#FAFBFE"
  light-surface: "#FDFDFF"
  light-surface-raised: "#EDEFF7"
  light-ink: "#151A3D"
  light-ink-muted: "#4C537D"
  light-ink-faint: "#646A90"
  light-primary: "#077490"
  light-primary-active: "#0A89AB"
  light-on-primary: "#F5FEFF"
  light-signal-wash: "#0774901A"
  light-signal-ring: "#07749059"
  light-danger: "#C53A30"
  light-danger-ink: "#FDF1EF"
  light-success: "#0F9D6C"
  light-scrim: "#151A3D6B"
typography:
  display:
    fontFamily: '-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif'
    fontSize: "23px"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "-0.02em"
  headline:
    fontSize: "21px"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "-0.02em"
  title:
    fontSize: "18px"
    fontWeight: 700
    lineHeight: 1.3
  body:
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.5
  label:
    fontSize: "11px"
    fontWeight: 700
    lineHeight: 1
    letterSpacing: "0.06em"
rounded:
  sm: "10px"
  md: "14px"
  lg: "20px"
  pill: "999px"
spacing:
  xs: "8px"
  sm: "10px"
  md: "12px"
  lg: "14px"
  xl: "16px"
  xxl: "20px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.sm}"
    height: "48px"
    padding: "0 16px"
  button-primary-hover:
    backgroundColor: "{colors.primary-active}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.sm}"
    height: "48px"
    padding: "0 16px"
  button:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    height: "48px"
    padding: "0 16px"
  button-ghost:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    height: "48px"
    padding: "0 16px"
  button-danger:
    backgroundColor: "{colors.danger}"
    textColor: "{colors.danger-ink}"
    rounded: "{rounded.sm}"
    height: "48px"
    padding: "0 16px"
  input-url:
    backgroundColor: "{colors.bg}"
    textColor: "{colors.ink}"
    rounded: "{rounded.sm}"
    height: "52px"
    padding: "0 14px"
  chip:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink-muted}"
    rounded: "{rounded.pill}"
    padding: "7px 14px"
  chip-active:
    backgroundColor: "{colors.signal-wash}"
    textColor: "{colors.primary}"
    rounded: "{rounded.pill}"
    padding: "7px 14px"
  card:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "15px"
---

# Design System: Harzad Mini App

## 1. Overview

**Creative North Star: "The Night Console"**

Harzad is a single-column, phone-first console (max 480px) embedded in Telegram: the place where media jobs get dispatched and a music library lives. The product personality is **fast, alive, unpretentious** (PRODUCT.md), and the visual system plays that straight: the room is dark navy, the surfaces recede, and the only light on the console is Signal Cyan — and that light always means something. Interactive, in progress, or yours. Everything else is quiet.

Density is instrument-panel logic: a 15px base size, 12–16px gutters, and 44–48px touch targets. Every element is one of three things — a reading (text), a control (button, chip, segment), or a status light (cyan/coral/mint). Motion is fast and functional: 120ms press response, 220–340ms entrances, 26ms grid stagger, one house curve (`cubic-bezier(.32,.72,0,1)`), and a global reduced-motion override that collapses it all. The system explicitly rejects PRODUCT.md's two anti-references — the **SaaS dashboard look** and the **corporate Telegram template** — and it rejects the 2026 cream/sand/beige habit: the brand's cream belongs in the logo and in a whisper of the ink text, never in a background.

**Key Characteristics:**
- Dark navy field, one cyan voice
- Tonal depth (four surface steps); shadows only for things that float
- Tactile controls: scale-on-press, instant focus rings
- Native font stack — zero web fonts, instant paint in the WebView
- Status-light semantics: cyan = alive/active/yours, coral = failed, mint = done
- Dark is the identity; light is a mirror, not a redesign

## 2. Colors

Near-black navy fields with one saturated cyan voice; coral and mint reserved strictly for status. Brand origin, sampled from `assets/logo.png`: navy ink #1A1E3D, cream #FBEEDB, electric cyan #3AE3FD.

### Primary
- **Signal Cyan** (#3AE3FD): the only saturated hue in the system. Primary button fills, the tab indicator, the play key, in-progress marks (progress bar, focus glow), selected states (active chip, active tag). Active/hover state lightens to **Signal Cyan Bright** (#8BEFFF). Text on Signal Cyan is always near-black (#051219), never white.
- **Signal Wash / Signal Ring** (#3AE3FD at 12% / 40% alpha): selected-state tints and the 3px focus glow. The wash is how cyan appears at rest without becoming a fill.

### Tertiary
- **Coral** (#FF7D72): failure text, destructive controls, error boxes; wash at 13% for error backgrounds. Never decorative.
- **Mint** (#4BE0A5): success state; wash at 15%. Never decorative.

### Neutral
- **Console Black** (#05070F): the wall behind the 480px column on wide screens.
- **Deep Navy** (#0A0D1E): the main field; the color the Telegram header is set to.
- **Raised Navy** (#0E1329): top bar, tab bar, composer — chrome one step up from the field.
- **Panel Navy** (#141A35): cards, sheets, toasts' neighbors — content containers.
- **Key Navy** (#1C2344): buttons, segment tracks, pressed/raised controls — the top of the tonal ramp.
- **Bone** (#F2EEE3): primary text. Slightly warm off-white — the brand's cream, in a whisper.
- **Periwinkle** (#A7AED0): secondary text; also the hairline source (13% rest, 28% strong).
- **Dust** (#7C84B0): tertiary text, placeholders, inactive tab labels.
- **Scrim** (#03050E at 66%): backdrop under sheets and the now-playing view.

**Light theme.** A one-for-one mirror of the same token map (light-page #E8EAF2 → light-surface #FDFDFF), auto-applied outside Telegram and when the Telegram surface is light. The accent shifts from electric cyan to **Deep Cyan** (#077490, active #0A89AB) to hold contrast on pale surfaces; ink flips to navy (#151A3D). Light mode never redesigns — it swaps values.

### Named Rules
**The One Light Rule.** Signal Cyan is the only saturated hue, and it must cover ≤ ~10% of any screen. When it appears it means exactly one of: *tap here*, *this is running*, *this is yours*. Scarcity is the point.

**The Dark Default Rule.** Dark is the identity theme. Light mode mirrors the same token map one-for-one; it is never a second design.

**The No-Warm-Bg Rule.** All neutrals are navy-tinted (OKLCH hue ≈ 272). Cream, sand, beige, or parchment backgrounds are prohibited anywhere. Warmth lives in the logo and in Bone's slight warmth — nothing else.

## 3. Typography

**Display Font:** system stack (-apple-system, BlinkMacSystemFont, "SF Pro Text", "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif)
**Body Font:** the same stack
**Character:** one native family in four weights. No web fonts — the app is a single-file build that must paint instantly inside a Telegram WebView, so personality comes from weight contrast (400/500/600/700) and tight display tracking, not from a typeface pairing.

### Hierarchy
- **Display** (700, 23px, line-height 1.2, tracking -0.02em): the hero line at the top of a tab ("My music"). The largest type in the app.
- **Headline** (700, 21px, line-height 1.2, tracking -0.02em): section heads inside a tab.
- **Title** (700, 16–18px, line-height 1.3): sheet titles and playlist names; two-line clamp with ellipsis.
- **Body** (400, 15px, line-height 1.5): base text. In a 480px column body lines run ~30–45 characters — short by geometry, don't pad.
- **Label** (700, 11px, tracking +0.06em, UPPERCASE): section labels; micro-stat labels at 10px / +0.07em.
- **UI** (600, 12.5–15px): buttons, chips, tile titles, tab labels.

### Named Rules
**The Native Stack Rule.** No web fonts, ever. The system stack *is* the typography.

**The Four Weight Rule.** Only 400 / 500 / 600 / 700 exist: body, chat bubbles, UI emphasis, headings and labels. No 300, no 800.

**The Tight Display Rule.** Negative tracking is reserved for Display and Headline, floored at -0.02em. Body and UI text never take negative tracking.

## 4. Elevation

Hybrid: **tonal layering at rest, shadows for things that leave the surface.** A resting card is flat — separation comes from a one-step tonal shift plus a 1px hairline. The two shadow tokens exist only for floating objects (track sheet, mini player, toast) and for the active segment button. Stacking is a documented systemic scale, never ad-hoc values: 5 sticky chip bar → 20 composer → 30 mini player → 40 sheet backdrop → 45/46 now-playing → 50 track sheet → 60 toast.

### Shadow Vocabulary
- **Float-1** (`0 10px 28px rgba(2,4,12,.5)`): first-order float — mini player, toast, active segment button, selection checkboxes. (Light theme: `rgba(21,26,61,.14)`.)
- **Float-2** (`0 20px 50px rgba(2,4,12,.6)`): second-order float — the track sheet, the heaviest object in the app. (Light theme: `rgba(21,26,61,.2)`.)

### Named Rules
**The Flat-At-Rest Rule.** Resting surfaces carry no shadow. A shadow appears only because something left the surface or because of state.

**The Hairline Rule.** Separation is 1px at Periwinkle 13% (28% for strong). No heavy borders, no colored border stripes, no `border-left` accents.

## 5. Components

Tactile and confident: every control answers a press with a 120ms scale-down on the house curve, and every interactive element has a visible focus ring.

### Buttons
- **Shape:** 10px radius, full-width, 48px tall (44px in secondary rows, 36–38px compact).
- **Primary:** Signal Cyan fill, near-black text (#051219), 600 weight — the action the user is there for.
- **Hover / Focus:** hover lightens to #8BEFFF; press = scale(.98) over 120ms; focus-visible = 2px Signal Cyan outline, 2px offset.
- **Secondary:** Key Navy (#1C2344) fill, Bone text.
- **Ghost:** transparent, 1px strong-hairline border; a `.danger` ghost variant flips text and border to Coral.
- **Danger solid:** Coral fill with near-black ink (#2A0B07 dark / #FDF1EF light).
- **Disabled:** opacity .45, no pointer events.

### Chips
- **Style:** pill (999px radius), Panel Navy fill, 1px strong hairline, Periwinkle text, 13px/600, 7×14 padding.
- **State:** active = Signal Wash fill + Signal Ring border + Signal Cyan text; press = scale(.96). Chips double as the back affordance and as removable tags (count badge + 26px remove key).

### Segmented Control
- Two-column grid inside a Key Navy track with 3px inset. Active segment = Panel Navy fill + Float-1 shadow, 32px tall. Used for quality/format choices.

### Cards / Containers
- **Corner style:** 14px radius.
- **Background:** Panel Navy, 1px rest hairline, no shadow at rest.
- **Internal padding:** 15px; 12px between cards.

### Inputs / Fields
- **Style:** the urlrow — 52px tall, Deep Navy field sitting on a panel, 1px strong hairline, 10px radius, leading icon in Dust.
- **Focus:** border → Signal Ring + 3px Signal Wash glow (`box-shadow: 0 0 0 3px`).
- **Placeholder:** Dust (#7C84B0) — it must stay legible, not fade.
- **Error:** 12.5px Coral field text, or a form-err box (danger wash fill, Coral border, 10px radius, leading icon).

### Grid Tile (music)
- Three-column grid (`repeat(3, minmax(0,1fr))`), square covers with a letter-tile fallback, 12.5px title (ellipsis) and 11.5px artist. Entrance: 340ms rise+fade, 26ms stagger per tile. Long titles must ellipsize via `min-width: 0` — the grid never widens.

### Bottom Sheet
- Backdrop: Scrim. Sheet: 20px top radius, Panel Navy, max 88dvh, slides up over 300ms on the house curve; 36×4 grabber; 32px circular close key.

### Mini Player
- Absolute bar above the tab bar: 14px radius, strong hairline, Float-1, 36px cover, 38px circular Signal Cyan play key (press scale .92). It follows the user across tabs — that is its whole job.

### Navigation (tab bar)
- Three columns, 58px + safe-area, Raised Navy, 1px top hairline. Inactive: Dust, 11px/600, 23px icon. Active: Signal Cyan + a 20×3px top indicator. The app's only primary navigation.

### State Box (empty / error)
- Centered 52px icon tile (Signal Wash or danger wash), 15px title, 13px description (max 270px), action button ≤ 180px. Every empty state and every error state is a state box — never bare text.

### Toast
- Fixed above the tab bar: Key Navy, strong hairline, 12px radius, 13px text, Float-1. The channel for non-intrusive acknowledgements; it never asks for a decision.

## 6. Do's and Don'ts

### Do:
- **Do** keep Signal Cyan scarce and meaningful — interactive, in-progress, or selected; ≤ ~10% of any screen.
- **Do** build depth from the four-step tonal ramp (bg → bg-raised → surface → surface-raised); reserve shadows for floating objects.
- **Do** respect the z-index scale (5 / 20 / 30 / 40 / 50 / 60) and the house curve `cubic-bezier(.32,.72,0,1)`.
- **Do** answer every press: scale .92–.98 over 120ms; every control gets a 2px focus ring.
- **Do** ellipsize long titles with `min-width: 0` so the 3-column grid can never break.
- **Do** keep touch targets ≥ 44px and honor `prefers-reduced-motion` (the global override collapses all animation).

### Don't:
- **Don't** drift into the **SaaS dashboard look** (PRODUCT.md anti-reference): no sidebars, no metric tiles, no admin-panel card grids.
- **Don't** drift into the **corporate Telegram template** (PRODUCT.md anti-reference): no stock blue/white, no emoji soup, no corporate tone.
- **Don't** use cream, sand, or beige backgrounds or warm neutral ramps — the brand's cream is a whisper in the ink, never a surface.
- **Don't** add a second accent hue. Coral and mint are status-only and never decorative.
- **Don't** shadow a resting card, or stack Float-2 on anything but the sheet.
- **Don't** reach outside the 5–60 z-scale (no 999 / 9999) or animate layout properties — transform and opacity only.
- **Don't** set letter-spacing tighter than -0.02em, or on anything below display size.
- **Don't** put white text on Signal Cyan — use #051219.
- **The test:** if a screen reads as a generic SaaS admin panel or a stock bot template, it is wrong; if the cyan covers more than ~10% of the surface, it has stopped being a signal.

## 7. RadioJavan Page

The `/radiojavan` page is the same Night Console, one step more media-forward: a
catalogue you can hear, not a library you already own. It reuses the entire
token map and every component above — **no new hue, no new shadow, no new
radius**. RadioJavan's own brand red is never used; RadioJavan is identified by
the wordmark in the header and a neutral "RadioJavan" badge, not by color.

### Layout regions

- **Header** (Raised Navy, sticky): back chip to Harzad, page title
  "RadioJavan" in Headline, and the search field on its own row.
- **Feed chips**: the existing chip row — Featured / Trending / Popular; the
  active chip is Signal Wash + Signal Cyan text.
- **Content**: the three-column song grid (`repeat(3, minmax(0,1fr))`,
  `min-width: 0` tiles) exactly as My music. Artists and playlists render as
  full-width rows (44px+ target, 56px cover, title + one muted line).
- **Overlays**: the existing mini player (z-30), song sheet (z-50), Now Playing
  (z-45/46). No bottom tab bar on this page; the header's back chip is the way
  out.

### Components added

- **Media hero** (artist / playlist): 84px art tile (or letter tile), Display
  name, one Label line for followers/track count, a 1px rest hairline below. No
  card shadow — it rests on the field.
- **Group label**: existing Label style (11px/700/uppercase/+0.06em, Periwinkle)
  with 14px top / 10px bottom rhythm.
- **Source badge**: pill chip, Panel Navy fill, strong hairline, Dust text,
  11px/600. It marks a saved row as RadioJavan; never a status color.
- **Save state**: the primary Play key stays Signal Cyan; Save is a secondary
  (Key Navy) button that becomes disabled + "Saved" on success. Progress uses
  the existing in-progress pattern (cyan rule), not a new spinner color.
- **Entry card** (Harzad download tab): one full-width row — Panel Navy fill,
  rest hairline, a Signal Wash icon tile, "RadioJavan" in title weight and one
  muted line. It navigates to `/radiojavan`; it is not a download card.
- **Saved rows**: a saved RJ row is a *library* row — same tile and sheet as
  My music, its source badge reading RadioJavan. Its Play key streams the
  Telegram copy; "Get again" restores it from the catalog when that copy is
  gone. Never stream a saved row from the public CDN.
- **Tile, two controls**: the tile body is the Play target (instant playback,
  no sheet); a small `.rj-tile-more` key with a 44px hit area sits in the
  cover's top-right corner and opens the sheet. Both are native buttons with
  distinct accessible names ("Play <title>…", "More about <title>"); the ⋯
  key uses Periwinkle text on a Raised Navy disc, never a new hue. Each
  control carries its own 2px focus ring.
- **Player add key**: while a catalog RadioJavan track plays, the player bar
  gains a 44px `.rj-pb-add` key before the transport key (Signal Wash fill,
  Signal Cyan icon, `aria-pressed` once saved). It is absent for library rows
  and previews. The save progress reuses the in-progress rule, and the toast
  is the existing saved message.
- **Home entry**: the Home keyboard carries `🎧 RadioJavan` (`rj:menu`) and
  `🎞 GIF packs` (`gif:menu`) in one row between the platform row and
  `📥 Tasks` / `📚 My music`, so both libraries are one tap from `/start`.
  Each edits the tapped card into its menu in place, like every other Home
  key.
- **Chat cards**: plain text, no images, five numbered songs per page, one
  `[▶ n] [⋯ n]` button row per track — the same rhythm as My music, so the
  chat surface never introduces a second card style. A tap edits the card in
  place after the upstream answer; empty and error reuse the honest sentence
  + Retry key.

### States and motion

- Loading: six skeleton tiles (existing `.skel`).
- Empty / error: the existing State Box, never bare text.
- Entrances: the 340ms rise + 26ms stagger from the grid; reduced motion
  collapses them.
- Press: the house 120ms scale; focus: 2px Signal Cyan ring at 2px offset.
- Keyboard: RadioJavan tiles and rows are native `<button>`s (Enter/Space
  activate; the tile's Play and More keys are separate buttons), the feed
  chips expose `aria-pressed`, Escape closes the song sheet before Now
  Playing, and the toast is `aria-live="polite"`. Library rows still use
  `role="button"` (pre-002 markup).
- Tokens: every `.rj-*` rule uses `var(--…)`; the gate scans them for any
  literal hex/rgb value (R15).

### Contrast table

WCAG AA for body text (4.5:1+). Tokens first, then the checked pairs; the gate
verifies every ratio below.

| Token | Value |
|---|---|
| ink | #F2EEE3 |
| ink-muted | #A7AED0 |
| bg | #0A0D1E |
| surface | #141A35 |
| ink-faint | #7C84B0 |
| primary | #3AE3FD |
| on-primary | #051219 |
| danger | #FF7D72 |
| light-ink | #151A3D |
| light-bg | #F3F4F9 |
| light-ink-muted | #4C537D |
| light-ink-faint | #646A90 |
| light-primary | #077490 |

| Pair (fg on bg) | fg | bg | Ratio |
|---|---|---|---|
| Body text on the navy field | ink | bg | 16.63:1 |
| Secondary text on the navy field | ink-muted | bg | 8.82:1 |
| Secondary text on a panel | ink-muted | surface | 7.82:1 |
| Placeholder on the navy field | ink-faint | bg | 5.31:1 |
| Signal on the navy field | primary | bg | 12.47:1 |
| Label on the Signal fill | on-primary | primary | 12.27:1 |
| Failure text on the navy field | danger | bg | 7.74:1 |
| Body text on the light field | light-ink | light-bg | 15.33:1 |
| Secondary text on the light field | light-ink-muted | light-bg | 6.73:1 |
| Placeholder on the light field | light-ink-faint | light-bg | 4.77:1 |
| Action text on the light field | light-primary | light-bg | 4.89:1 |
