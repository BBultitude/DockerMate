# DockerMate Design Language

Extracted from `frontend/templates` (Tailwind v3.0 in the browser, Alpine.js) on 2026-12-30, counts are class uses across all templates. It records what the app already does. It is not the architecture document (that is `DESIGN-v3.md`, see `CLAUDE.md`).

## Visual Theme
Calm, dense, dark control panel. Slate surfaces, blue for the primary action, green / amber / red only for state. Built for a home lab: information first, no decoration.

## Color
Tailwind slate and the default palette; no custom colours. Page background is `--bg-primary` `#0f172a` (slate-900).

| Role | Token | Used for |
|---|---|---|
| Page | `bg-slate-900` (50) | body |
| Card / panel | `bg-slate-800` (123) | cards, modals, tab bar uses `bg-gray-800` to match the desktop nav |
| Field / secondary button | `bg-slate-700` (96), hover `bg-slate-600` | inputs, Cancel, filters |
| Text primary | `text-slate-100` | headings |
| Text secondary | `text-slate-300` (116), `text-slate-400` (160) | body, labels |
| Text muted | `text-slate-500` (90) | hints, meta |
| Primary action | `bg-blue-600` (46), hover `bg-blue-700` | main buttons, active nav |
| Link / info | `text-blue-400` | links, active tab |
| Success / running | `bg-green-900` + `text-green-300`, `text-green-400`, solid `bg-green-600` | running, healthy |
| Warning / update | `bg-yellow-900` + `text-yellow-300`, amber-600 buttons | update available, caution |
| Danger | `bg-red-600` / `bg-red-900` + `text-red-300` | stop, delete, errors |
| Extra | purple-600 update, indigo-600 retag, orange = external | single-purpose buttons |
| Command text | `text-green-400` on `bg-slate-900`, `font-mono` | every Docker command shown |

State is never colour alone: badges and buttons also carry a word (RUNNING, EXTERNAL, NEWER IMAGE READY).

## Typography
System sans (Tailwind default) and the default mono stack for commands, names, image tags. Scale is Tailwind's: `text-xs` (157), `text-sm` (305, the working size), `text-lg`/`xl`/`2xl` for headings, `text-3xl` page titles. Weights: `font-medium` (103) for buttons and labels, `font-semibold` (72) card titles, `font-bold` (47) page titles. Uppercase `text-xs` for badges.

## Layout
Content column `max-w-7xl mx-auto px-4 sm:px-6 lg:px-8`. Cards: `rounded-lg` (98) with `p-4` / `p-6`. Controls: `rounded` (252) or `rounded-md` (68), pills `rounded-full`. Spacing is the 4 px Tailwind scale; common: `py-2`, `px-3`, `px-4`, `gap-2`..`gap-4`. Shadows only on overlays and bars (`shadow-lg`, `shadow-xl`).

## Components (existing)
Cards with status badges; top navigation; modal (overlay + panel); toast; confirm dialog showing the Docker command (typed name for prod); command strip (log of equivalent commands); CLI panel (live "Docker CLI equivalent" box); filter row; managed / external badges; Alpine `x-data` per page.

## Phone shell (below `lg` = 1024 px, added in the phone UI work)
- **Navigation:** from `lg` up the original single-row nav. Below `lg`: sticky top bar (page title, health dot linking to `/health`) and a fixed bottom tab bar with Home, Containers, Stacks, Images, More. More is a bottom sheet with Networks, Volumes, Health, Converter, Settings, Logout. Active tab `text-blue-400` plus `aria-current="page"`.
- **Modals:** below `md` (768 px) every `.fixed.inset-0.items-center.justify-center` overlay is a bottom sheet: full width, `max-height: 90dvh`, scrolls inside, rounded top corners. Do not write per-modal phone styles; use that overlay pattern.
- **Touch targets:** at least 44 x 44 px for anything the thumb must hit (tabs, sheet actions, Run/Cancel, primary card actions). Dense desktop controls may stay smaller from `lg`.
- **Inputs:** 16 px font on phones (stops iOS zooming on focus).
- **Full-screen task views:** add `sheet-full` to a modal panel (Details, Logs, Create, Edit forms): below `md` it fills the screen (`100dvh`, square corners). Fields and buttons inside any sheet are at least 44 px.
- **Status chips:** a row of pill buttons (`All n`, `Running n`, `Stopped n`, `Updates n`) that sets the list filter; selected = `bg-blue-600`, others `bg-slate-800` with a border; `aria-pressed` on each.
- **Card actions on phones:** at most the 2-3 actions used most (Start/Stop/Restart, Update) as 48 px buttons, plus a `⋯` button that opens one shared actions sheet; every row in the sheet calls the same handler as the desktop button. Desktop keeps the full button row (`hidden lg:flex`).
- **Phone-first ordering:** status first (health card, warnings), detail later. Use `flex flex-col` with `order-*` below `lg` and `lg:block` on desktop.
- **Dialogs:** every overlay (`.fixed.inset-0.items-center.justify-center`) is handled by one script in `base.html`: it gets `role="dialog"`, focus moves in, Tab stays inside, Esc closes it (a click on its backdrop, else its Cancel/Close button) and focus returns to the control that opened it. Overlays that already have `role=dialog` (command confirm, More sheet) are left alone. Do not add per-modal Esc/focus code.
- **Checkboxes and fields:** below `md` a label that wraps a checkbox is a 44 px flex row; below `lg` every text input and select is at least 44 px tall; sheet buttons are at least 44 x 44.
- **Wrapping button groups:** page-level filters are `flex flex-wrap` chip rows with `aria-pressed`, never a non-wrapping row (this is what made Images and Networks scroll sideways). Card action rows are `grid grid-cols-N` on phones and `lg:flex` on desktop.
- **Result below the fold:** when a phone form produces its output underneath (Converter), scroll the output card into view (`matchMedia('(max-width: 1023px)')`).
- **Healthy rows stay small:** a health domain with no warnings is one compact row on phones; only warnings and errors get a full card.
- **Wide content scrolls inside its card** (topology map, YAML, logs), never the page.
- **Stacking:** tab bar `z-30`, top bar `z-30`, command strip `z-40` (sits above the tab bar), modals `z-40`/`z-50`, toasts `z-50`. Bottom toasts are lifted above the tab bar and strip.
- **Safe area:** `viewport-fit=cover`; bars add `env(safe-area-inset-*)`.
- **No sideways scroll:** `scrollWidth <= innerWidth` on every page; long names truncate or wrap.

## Do
- Reuse the slate surfaces and the state colours above; add a colour only for a new state.
- Show the Docker command for every action through the existing `$store.cli` (preview, confirm, command strip).
- Put the primary action first and big on phones; move the rest into a "..." sheet.
- Pair every status colour with a word or icon.
- Test at 360, 390, 768 and 1440 px wide.

## Don't
- Don't hide desktop-only controls with no phone path; move them into a sheet.
- Don't add a new modal style; use the overlay pattern so the bottom-sheet rule applies.
- Don't use fixed widths that exceed 360 px.
- Don't rely on hover for anything on the phone.
- Don't add a build step or library for styling (Tailwind runs in the browser, offline).

## Agent Prompt Guide
- Dark only. Page `bg-slate-900`, cards `bg-slate-800`, primary `bg-blue-600`; state colours are green, amber (yellow), red.
- Keep the Docker CLI visible: every mutating action goes through `Alpine.store('cli').run(...)`.
- Phone shell breakpoints: tab bar below `lg`, bottom-sheet modals and 16 px inputs below `md`.
- 44 px minimum touch targets on phones; no horizontal page scroll.
- Values here are extracted, not designed from scratch: change them only on request.
