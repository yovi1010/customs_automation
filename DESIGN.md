# Enterprise Web App Design System: Customs Assistant

## 1. Design Philosophy
*   **Data-First Minimalism:** The UI is a stage for the data. Remove all non-essential decorative elements (gradients, heavy shadows, rounded corners > 8px) to maximize focus.
*   **Aesthetic Utility:** Beauty comes from perfect alignment, consistent spacing, and clear hierarchy. 
*   **Cognitive Efficiency:** Group related data using "Containment" (cards/borders) and "Proximity" (8px grid) to reduce the mental effort required to scan complex customs records.

## 2. Color Palette
We use a refined, neutral-heavy palette. Avoid using raw Bootstrap colors (e.g., `primary`, `success`) directly without checking these hex codes.

### Brand & Core Neutrals
*   **Nav/Chrome Background:** `#1E293B` (Deep Slate) - Primary framing only.
*   **App Canvas:** `#F8FAFC` (Ghost White) - Background for the main workspace.
*   **Surface/Card:** `#FFFFFF` (Pure White) - All interactive surfaces and data containers.
*   **Hairline Border:** `#E2E8F0` (Slate-200) - Used for 1px solid borders. This is our primary divider.

### Typography
*   **High-Contrast (Titles/Keys):** `#0F172A` (Slate-900) - For anything that must be read first.
*   **Standard (Body/Values):** `#334155` (Slate-700) - Primary reading color.
*   **Muted (Metadata/Hints):** `#64748B` (Slate-500) - For timestamps, labels, and secondary info.

### Semantic & Action
*   **Action Blue:** `#2563EB` (Vibrant Blue) - Use for buttons, active tabs, and primary interactive icons.
*   **Success:** Surface `#DCFCE7`, Text `#166534`.
*   **Warning:** Surface `#FEF9C3`, Text `#854D0E`.
*   **Error/Critical:** Surface `#FEE2E2`, Text `#991B1B`.

## 3. Typography & Hierarchy
*   **System Stacks:** `Inter`, `Segoe UI`, `Roboto`, `sans-serif`.
*   **Code/TARIC:** `JetBrains Mono`, `SF Mono`, `monospace`. (Use for TARIC codes and technical IDs).
*   **Scale:**
    *   **Page Title:** 24px / Bold / Slate-900
    *   **Section Header:** 16px / Semi-Bold / Slate-900 / Tracking -0.01em
    *   **Body Content:** 14px / Regular / Slate-700 / Leading 1.5
    *   **Meta/Label:** 12px / Medium / Slate-500 / Uppercase for labels.

## 4. Layout & Spacing
*   **The 8px Rule:** All margins and padding must be multiples of 8 (8, 16, 24, 32, 48).
*   **Standard Card Padding:** `24px` for headers, `16px` for internal body content.
*   **Radius:** 
    *   Buttons/Inputs: `6px`.
    *   Cards/Panels: `8px`.
*   **Elevation:** Use `box-shadow: 0 1px 2px 0 rgba(0, 0, 0, 0.05)` for cards. Floating elements (modals/dropdowns) use `box-shadow: 0 10px 15px -3px rgba(0, 0, 0, 0.1)`.

## 5. Specific Component Specs

### AG Grid (The Review Table)
*   **Row Height:** 48px (Standard) or 40px (Compact).
*   **Header:** Slate-50 background, 12px Semi-Bold text.
*   **Selection:** Use Action Blue for the checkbox and a subtle `#EFF6FF` background for selected rows.

### Item Detail Panel (Side Sheet)
*   **Width:** Fixed `420px`.
*   **Structure:** Header with "Status Badge" -> Summary Statistics -> Document Preview -> Full Logic Accordion.
*   **Accordions:** Use "Flush" style (no outer border) to keep the panel feeling light.

### Chat Interface
*   **User Bubble:** Action Blue (`#2563EB`) with White text. Aligned Right.
*   **Assistant Bubble:** White background with 1px Slate-200 border. Aligned Left.
*   **Input:** Multi-line textarea that auto-expands.

## 6. Interaction States
*   **Hover:** Buttons should darken by 10%. Cards should increase shadow slightly.
*   **Active:** 2px solid Action Blue ring for keyboard focus (Accessibility).
*   **Disabled:** Opacity 50%, `cursor: not-allowed`.
