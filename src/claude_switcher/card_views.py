"""Draws the account cards and the near-limit banner inside the menu.

NSMenu gives a custom view hover and arrow-key highlighting, but no Return key, no
shortcuts and no click action: MenuRow adds those, so a card behaves like a normal item.
"""

import objc
from AppKit import (
    NSAppearanceNameAqua,
    NSAppearanceNameDarkAqua,
    NSBezierPath,
    NSColor,
    NSCompositingOperationSourceOver,
    NSEventModifierFlagCommand,
    NSFont,
    NSFontAttributeName,
    NSFontWeightMedium,
    NSFontWeightRegular,
    NSFontWeightSemibold,
    NSForegroundColorAttributeName,
    NSLineBreakByTruncatingTail,
    NSMakeRect,
    NSMakeSize,
    NSMutableParagraphStyle,
    NSParagraphStyleAttributeName,
    NSView,
    NSViewWidthSizable,
)
from Foundation import NSInsetRect, NSString

from claude_switcher.account_card import AccountCard

MENU_WIDTH = 348
MARGIN = 6  # card edge to menu edge
PADDING = 10  # card edge to its content
ICON_SIZE = 28
TEXT_X = MARGIN + PADDING + ICON_SIZE + 10
HEADER_HEIGHT = 46
BAR_ROW_HEIGHT = 17
BOTTOM_PADDING = 9
# Every card reserves this many bars, so a card keeps its height while usage loads.
MIN_BARS = 2
VALUE_WIDTH = 58
RESET_WIDTH = 84
BANNER_HEIGHT = 44

_SELECT_KEYS = (36, 76, 49)  # Return, Enter, Space

# (light, dark) sRGB. Text colors keep at least 4.5:1 on the menu background.
PALETTE = {
    "text": (0x0F172A, 0xF8FAFC),
    "muted": (0x334155, 0xD5DCE6),
    "ok": (0x10B981, 0x34D399),
    "warn": (0xF59E0B, 0xFBBF24),
    "critical": (0xF43F5E, 0xFB7185),
    "ok_text": (0x047857, 0x86EFC4),
    "warn_text": (0x7C2D12, 0xFCD34D),
    "critical_text": (0x881337, 0xFFD0D7),
    "button": (0x1D4ED8, 0x2563EB),
    "button_text": (0xFFFFFF, 0xFFFFFF),
}
# Tints over the menu: (white level, alpha) for (light, dark).
TINTS = {
    "track": ((0, 0.12), (1, 0.16)),
    "badge": ((0, 0.07), (1, 0.12)),
    "hover": ((0, 0.07), (1, 0.07)),
    "active": ((1, 0.75), (1, 0.08)),
    "outline": ((0, 0.12), (1, 0.30)),
}


def _is_dark(view) -> bool:
    match = view.effectiveAppearance().bestMatchFromAppearancesWithNames_([NSAppearanceNameAqua, NSAppearanceNameDarkAqua])
    return match == NSAppearanceNameDarkAqua


def _color(name: str, dark: bool, alpha: float = 1.0):
    if name in TINTS:
        white, tint = TINTS[name][dark]
        return NSColor.colorWithWhite_alpha_(white, tint)
    rgb = PALETTE[name][dark]
    red, green, blue = (rgb >> 16 & 255) / 255, (rgb >> 8 & 255) / 255, (rgb & 255) / 255
    return NSColor.colorWithSRGBRed_green_blue_alpha_(red, green, blue, alpha)


def _font(size: float, weight=NSFontWeightRegular):
    # Same-width digits, so numbers do not jump when they change.
    return NSFont.monospacedDigitSystemFontOfSize_weight_(size, weight)


def _width(text: str, font) -> float:
    return NSString.stringWithString_(text).sizeWithAttributes_({NSFontAttributeName: font}).width


def _draw_text(text: str, x: float, y: float, width: float, font, color, align: str = "left") -> None:
    """One line, cut with an ellipsis when it does not fit."""
    if not text or width <= 0:
        return
    style = NSMutableParagraphStyle.alloc().init()
    style.setLineBreakMode_(NSLineBreakByTruncatingTail)
    if align == "right":
        x += max(0, width - _width(text, font) - 0.5)
    NSString.stringWithString_(text).drawInRect_withAttributes_(
        NSMakeRect(x, y, width, font.pointSize() * 1.5),
        {NSFontAttributeName: font, NSForegroundColorAttributeName: color, NSParagraphStyleAttributeName: style},
    )


def _rounded(rect, radius: float):
    return NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius)


def _draw_pill(text: str, right: float, y: float, height: float, font, fill, color) -> float:
    """A filled label ending at `right`. Returns its left edge."""
    width = _width(text, font) + 11
    fill.setFill()
    _rounded(NSMakeRect(right - width, y, width, height), 4).fill()
    text_height = font.ascender() - font.descender()
    _draw_text(text, right - width + 5.5, y + (height - text_height) / 2, width, font, color)
    return right - width


class MenuRow(NSView):
    """A menu item's view that can be hovered, clicked and used from the keyboard."""

    def initWithHeight_(self, height):
        self = objc.super(MenuRow, self).initWithFrame_(NSMakeRect(0, 0, MENU_WIDTH, height))
        if self is not None:
            self.setAutoresizingMask_(NSViewWidthSizable)
        return self

    def isFlipped(self):
        return True

    def acceptsFirstResponder(self):
        # Not by default: the first card would take the focus when the menu opens, and the
        # first press of the down arrow would skip it. HeaderView takes it instead.
        return getattr(self, "_may_focus", False)

    @objc.python_method
    def take_focus(self):
        """Receive the keyboard; called when the arrow keys or the pointer reach this row."""
        self._may_focus = True
        if self.window() is not None:
            self.window().makeFirstResponder_(self)
        self._may_focus = False

    def acceptsFirstMouse_(self, _event):
        return True

    @objc.python_method
    def highlighted(self) -> bool:
        item = self.enclosingMenuItem()
        return bool(item and item.isEnabled() and item.isHighlighted())

    @objc.python_method
    def _choose(self):
        item = self.enclosingMenuItem()
        if item is None or not item.isEnabled():
            return
        menu = item.menu()
        menu.cancelTracking()
        menu.performActionForItemAtIndex_(menu.indexOfItem_(item))

    def mouseUp_(self, event):
        # Pressed here but released elsewhere means the user changed their mind.
        if self.mouse_inRect_(self.convertPoint_fromView_(event.locationInWindow(), None), self.bounds()):
            self._choose()

    def keyDown_(self, event):
        if event.keyCode() in _SELECT_KEYS:
            self._choose()
            return
        # The highlighted row receives every key, so pass shortcuts (⌘2, ⌘Q) to the menu.
        menu = self.enclosingMenuItem().menu()
        if event.modifierFlags() & NSEventModifierFlagCommand and menu.performKeyEquivalent_(event):
            menu.cancelTracking()
            return
        objc.super(MenuRow, self).keyDown_(event)


class HeaderView(MenuRow):
    """Holds a section title. Has the keyboard until a row is highlighted, so the shortcuts
    work as soon as the menu opens."""

    def acceptsFirstResponder(self):
        return True


class AccountCardView(MenuRow):
    """Logo, name, plan, status and one bar per usage window."""

    @objc.python_method
    def show(self, card: AccountCard, image) -> None:
        self._card, self._image = card, image
        height = HEADER_HEIGHT + BAR_ROW_HEIGHT * max(MIN_BARS, len(card.bars)) + BOTTOM_PADDING
        if self.frame().size.height != height:
            self.setFrameSize_(NSMakeSize(self.frame().size.width, height))
        self.setToolTip_(card.tooltip)
        self.setNeedsDisplay_(True)

    def drawRect_(self, _dirty):
        card = getattr(self, "_card", None)
        if card is None:
            return
        dark, hovered = _is_dark(self), self.highlighted()
        box = NSInsetRect(self.bounds(), MARGIN, 2)
        right = box.origin.x + box.size.width - PADDING
        faded = 1.0 if card.enabled else 0.55

        if card.active or hovered:
            path = _rounded(NSInsetRect(box, 0.5, 0.5), 9)
            _color("active" if card.active else "hover", dark).setFill()
            path.fill()
            if card.active:
                if hovered:
                    _color("hover", dark).setFill()
                    path.fill()
                _color("outline", dark).setStroke()
                path.setLineWidth_(1)
                path.stroke()

        if self._image is not None:
            self._image.drawInRect_fromRect_operation_fraction_respectFlipped_hints_(
                NSMakeRect(MARGIN + PADDING, 11, ICON_SIZE, ICON_SIZE), ((0, 0), (0, 0)),
                NSCompositingOperationSourceOver, faded, True, None,
            )

        self._draw_heading(card, dark, hovered, right, faded)
        for index, bar in enumerate(card.bars):
            self._draw_bar(bar, HEADER_HEIGHT + index * BAR_ROW_HEIGHT, dark, right)

    @objc.python_method
    def _draw_heading(self, card, dark, hovered, right, faded):
        text, muted = _color("text", dark, faded), _color("muted", dark)
        small = _font(10, NSFontWeightMedium)
        edge = right
        if hovered and not card.active:
            edge = _draw_pill("Switch", right, 11, 17, small, _color("button", dark), _color("button_text", dark))
        elif card.shortcut:
            edge = _draw_pill(card.shortcut, right, 11, 17, small, _color("badge", dark), muted)

        name_font, plan_font = _font(13, NSFontWeightSemibold), _font(9, NSFontWeightSemibold)
        plan = card.plan.upper()
        plan_width = _width(plan, plan_font) + 11
        name_width = min(_width(card.name, name_font) + 1, edge - TEXT_X - plan_width - 14)
        _draw_text(card.name, TEXT_X, 9, name_width, name_font, text)
        _draw_pill(plan, TEXT_X + name_width + 6 + plan_width, 10.5, 14, plan_font, _color("badge", dark), muted)

        x, status_font = TEXT_X, _font(11)
        if card.active:
            label = "\u2713 Active"
            _draw_text(label, x, 26, 80, _font(11, NSFontWeightMedium), _color("ok_text", dark))
            x += _width(label, _font(11, NSFontWeightMedium))
            if card.status:
                _draw_text(" \u00b7 ", x, 26, 20, status_font, muted)
                x += _width(" \u00b7 ", status_font)
        color = _color("warn_text", dark) if card.problem else muted
        _draw_text(card.status, x, 26, right - x, status_font, color)

    @objc.python_method
    def _draw_bar(self, bar, y, dark, right):
        muted = _color("muted", dark)
        font, value_font = _font(11), _font(11, NSFontWeightSemibold)
        _draw_text(bar.label, TEXT_X, y, 24, font, muted)
        _draw_text(bar.reset, right - RESET_WIDTH, y, RESET_WIDTH, font, muted, "right")
        value_right = right - RESET_WIDTH - 4
        value_color = {"ok": _color("text", dark), "unknown": muted}.get(bar.level) or _color(f"{bar.level}_text", dark)
        _draw_text(bar.value, value_right - VALUE_WIDTH, y, VALUE_WIDTH, value_font, value_color, "right")

        track = NSMakeRect(TEXT_X + 24, y + 5, value_right - VALUE_WIDTH - 4 - TEXT_X - 24, 5)
        _color("track", dark).setFill()
        _rounded(track, 2.5).fill()
        if bar.fraction > 0 and bar.level != "unknown":
            _color(bar.level, dark).setFill()
            # At least a dot, so 1% does not look like 0%.
            _rounded(NSMakeRect(track.origin.x, track.origin.y, max(5, track.size.width * bar.fraction), 5), 2.5).fill()


class SuggestionView(MenuRow):
    """'Near the limit. Switch to X?' The whole row is the button."""

    @objc.python_method
    def show(self, title: str, detail: str) -> None:
        self._texts = (title, detail)
        self.setToolTip_(f"{title}. {detail}")
        self.setNeedsDisplay_(True)

    def drawRect_(self, _dirty):
        if not getattr(self, "_texts", None):
            return
        dark, hovered = _is_dark(self), self.highlighted()
        title, detail = self._texts
        box = NSInsetRect(self.bounds(), MARGIN + 0.5, 2.5)
        path = _rounded(box, 8)
        _color("warn", dark, 0.28 if hovered else 0.16).setFill()
        path.fill()
        _color("warn", dark, 0.55).setStroke()
        path.stroke()
        right = box.origin.x + box.size.width - PADDING
        edge = _draw_pill("Switch", right, 13, 18, _font(11, NSFontWeightSemibold), _color("button", dark), _color("button_text", dark))
        width = edge - MARGIN - PADDING - 8
        _draw_text(title, MARGIN + PADDING, 7, width, _font(11.5, NSFontWeightSemibold), _color("text", dark))
        _draw_text(detail, MARGIN + PADDING, 22, width, _font(11), _color("muted", dark))
