# Design

## Source of truth
- Status: Active
- Last refreshed: 2026-11-29
- Primary product surfaces: tmux `agent-workflow-monitor` board and review-live pane
- Evidence reviewed: `docs/monitor.md`, `agent-notify/status.py`, `src/agent_workflow/monitor_data.py`, current 104x27 monitor capture

## Brand
- Personality: operational, calm, trustworthy, compact
- Trust signals: explicit state, timestamps, bounded warnings, no inferred completion
- Avoid: hidden tasks, flickering sections, prose-heavy rows, ambiguous color-only meaning

## Product goals
- Goals: show requirements, plans, assignment, agents, reviews, and next actions without leaving tmux
- Non-goals: replace GitHub, render full logs, or mutate task state from display formatting
- Success signals: critical sections remain visible during GitHub failure and on 16–29 row terminals

## Personas and jobs
- Primary personas: operator supervising multiple AI agents; developer checking one task
- User jobs: identify active/blocked/unassigned work, see the next action, detect review/merge state
- Key contexts of use: narrow tmux panes, intermittent GitHub access, long-running sessions

## Information architecture
- Primary navigation: tmux session switching and `r`/`q` monitor keys
- Core screens: cross-review, Orchestrator summary, agents, assigned/running/completed tasks
- Content hierarchy: local workflow state remains visible even when remote review data is loading/stale

## Design principles
- Stable sections: remote refresh must not blank local state
- Scan by columns: repeated task fields use aligned whitespace-separated columns
- Action last: the final task column begins with `次=` and contains PR/test/review evidence
- Tradeoffs: truncate detail before hiding task existence

## Visual language
- Color: existing ANSI semantic colors; text labels remain mandatory
- Typography: terminal monospace
- Spacing/layout rhythm: one row per entity, two-space section indent and two spaces between aligned columns
- Shape/radius/elevation: not applicable
- Motion: in-place refresh only; no scrolling animation
- Imagery/iconography: existing state glyphs only

## Components
- Existing components to reuse: `truncate_display`, `display_width`, `short_text`, section headers
- New/changed components: adaptive task column formatter and monitor process supervisor
- Variants and states: assigned, coding, test, review, done, error, omitted
- Token/component ownership: `monitor_data.py` owns task row formatting; `status.py` owns frame layout

## Accessibility
- Target standard: readable without color and without horizontal scrolling
- Keyboard/focus behavior: preserve `r`, `q`, tmux prefix navigation
- Contrast/readability: retain current terminal palette and explicit labels
- Screen-reader semantics: plain text column order is stable
- Reduced motion and sensory considerations: no flashing; stale data is labeled

## Responsive behavior
- Supported breakpoints/devices: terminal widths 80–210 columns; heights 16+
- Layout adaptations: proportional columns; compact fallback below minimum width
- Touch/hover differences: not applicable

## Interaction states
- Loading: retain last review rows; show short loading/stale status
- Empty: explicit zero/none text
- Error: aggregate remote errors; preserve local sections
- Success: timestamps and review labels
- Disabled: automation flags shown through state rather than hidden behavior
- Offline/slow network: use bounded stale cache

## Content voice
- Tone: concise Japanese operational language
- Terminology: `要件`, `計画`, `未割当`, `次`, `PR`, `test`, `review`
- Microcopy rules: state the reason and next operator action; never say “none” when rows are merely omitted

## Implementation constraints
- Framework/styling system: Python terminal renderer and tmux; no new dependencies
- Design-token constraints: existing ANSI constants
- Performance constraints: local state rendering every 3 seconds; GitHub refresh isolated in background
- Compatibility constraints: preserve existing substring-based tests and command keys
- Test/screenshot expectations: frame <= terminal height; each row <= display width; current pane capture is baseline

## Open questions
- [ ] Reattach `Screenshot_28.png` for final visual comparison / user / visual fidelity
