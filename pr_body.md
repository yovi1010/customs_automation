## Summary
Implements the decoupling of row selection checkboxes from side sheet triggers in the Result Review table.

## Changes
- **Checkbox Isolation**: Checkboxes now have `event.stopPropagation()` to prevent triggering the row click handler that opens the side sheet
- **Row Clickability**: Entire table rows (except checkbox area) are clickable to open the Item Details side sheet
- **Visual States**:
  - Row Hover: `#F8FAFC` (App Canvas) per DESIGN.md
  - Active Row (Sheet Open): `#EFF6FF` (Subtle Action Blue) per DESIGN.md
  - Checkbox Selection: Uses Action Blue (`#2563EB`) for checkboxes and `#EFF6FF` background
- **JavaScript Handling**: Added `toggleRowSelection()` function and "select all" checkbox functionality
- **Active Row Tracking**: Modified `_build_review_rows()` and `ReviewTable()` to accept an optional `active_idx` parameter to highlight the currently viewed row
- **HTMX Integration**: Item detail route now returns OOB swap to update table highlighting

## Testing
- Added `tests/test_row_selection_decoupling.py` with 4 tests covering:
  - Checkbox click handling
  - Active row highlighting
  - CSS style definitions
  - ReviewTable integration

## Acceptance Criteria
- [x] Checkbox clicks no longer open side sheet
- [x] Row clicks (excluding checkbox) open side sheet
- [x] Hover state uses correct background color
- [x] Active row has distinct background when side sheet is open
- [x] Checkbox selection works independently with visual feedback

Closes Ticket 3