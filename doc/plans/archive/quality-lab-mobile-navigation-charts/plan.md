# Quality Lab mobile navigation and charts

## Goal

Improve the Quality Lab mobile experience by replacing the crowded horizontal workspace navigation with a native select menu and making trend/detail charts easier to read at narrow widths.

## Scope

- Add a mobile-only workspace selector that routes through the existing page and dialog actions.
- Keep the desktop navigation and existing deep links unchanged.
- Tune narrow-screen chart sizing, spacing, and chart-footnote layout without changing the data model or chart semantics.
- Verify navigation and chart behavior with JavaScript tests and a running mobile viewport.

## Acceptance criteria

- At mobile widths, one accessible selector exposes all workspace pages plus bean and AI settings actions.
- Selecting a page updates the same workspace state as the desktop navigation and reflects the current page.
- Desktop navigation remains visible and functional at desktop widths.
- Overview, history detail, and report charts fit the viewport without horizontal document overflow and retain readable labels and controls.
- Existing Quality Lab tests pass.
