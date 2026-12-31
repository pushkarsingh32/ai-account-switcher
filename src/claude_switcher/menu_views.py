"""Custom AppKit views for menu rows that plain NSMenuItems cannot express."""

import objc
from AppKit import (
    NSApplication,
    NSBezierPath,
    NSButton,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSFontWeightRegular,
    NSForegroundColorAttributeName,
    NSImage,
    NSKernAttributeName,
    NSMakeRect,
    NSMakeSize,
    NSTextField,
    NSView,
    NSViewMinXMargin,
)
from Foundation import (
    NSAttributedString,
    NSDate,
    NSDateFormatter,
    NSDateFormatterMediumStyle,
    NSDateFormatterShortStyle,
    NSMutableAttributedString,
    NSObject,
)

from claude_switcher.card_views import MARGIN, MENU_WIDTH, PADDING, HeaderView, MenuRow

HEADER_HEIGHT = 24
LEFT_INSET = MARGIN + PADDING  # lines up with the cards' logos
BUTTON_SIZE = 18

_live_targets: list = []


def release_targets() -> None:
    """Drop button targets of the previous menu; call before rebuilding it."""
    _live_targets.clear()


class _ButtonTarget(NSObject):
    """Bridges an NSButton click to a Python callable."""

    def initWithCallback_(self, callback):
        self = objc.super(_ButtonTarget, self).init()
        if self is None:
            return None
        self._callback = callback
        return self

    def clicked_(self, _sender):
        self._callback()


class MenuOpenDelegate(NSObject):
    """NSMenu delegate that calls back when the menu is about to open and after it closes."""

    def initWithOpen_close_(self, on_open, on_close):
        self = objc.super(MenuOpenDelegate, self).init()
        if self is None:
            return None
        self._on_open, self._on_close = on_open, on_close
        return self

    def menuWillOpen_(self, _menu):
        self._on_open()

    def menuDidClose_(self, _menu):
        self._on_close()

    def menu_willHighlightItem_(self, _menu, item):
        view = item.view() if item is not None else None
        if isinstance(view, MenuRow):
            view.take_focus()


def _header_label(text: str, font, x: float) -> NSTextField:
    label = NSTextField.labelWithString_(text)
    label.setFont_(font)
    label.setTextColor_(NSColor.secondaryLabelColor())
    label.sizeToFit()
    label.setFrameOrigin_((x, (HEADER_HEIGHT - label.frame().size.height) / 2))
    return label


def section_header(title: str, on_refresh=None) -> tuple[NSView, NSTextField]:
    """Section title on the left and, optionally, a refresh button on the right.
    Also returns the small label next to the title, for "Refreshing".

    The view stretches to the menu's width and the button stays
    pinned to the right edge (NSViewMinXMargin).
    """
    view = HeaderView.alloc().initWithHeight_(HEADER_HEIGHT)

    small = NSFont.smallSystemFontSize()
    label = _header_label(title, NSFont.boldSystemFontOfSize_(small), LEFT_INSET)
    view.addSubview_(label)
    status = _header_label("Refreshing\u2026", NSFont.systemFontOfSize_(small), LEFT_INSET + label.frame().size.width + 6)
    status.setHidden_(True)
    view.addSubview_(status)

    if on_refresh is not None:
        x = MENU_WIDTH - BUTTON_SIZE - LEFT_INSET
        button = NSButton.alloc().initWithFrame_(
            NSMakeRect(x, (HEADER_HEIGHT - BUTTON_SIZE) / 2, BUTTON_SIZE, BUTTON_SIZE)
        )
        image = NSImage.imageWithSystemSymbolName_accessibilityDescription_("arrow.clockwise", "Refresh usage")
        button.setImage_(image)
        button.setBordered_(False)
        button.setToolTip_("Refresh usage")
        button.setAutoresizingMask_(NSViewMinXMargin)
        target = _ButtonTarget.alloc().initWithCallback_(on_refresh)
        button.setTarget_(target)
        button.setAction_("clicked:")
        _live_targets.append(target)  # NSButton holds its target weakly; keep it alive
        view.addSubview_(button)
    return view, status


def symbol(name: str, description: str):
    """A template SF Symbol image for a menu item, or None on systems without it."""
    image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, description)
    if image is not None:
        image.setTemplate_(True)
    return image


AVATAR_SIZE = 28
BAR_ICON_SIZE = 18
CORNER = 0.22  # corner radius of company logos, as a share of the size


def _shape(rect, circle: bool):
    if circle:
        return NSBezierPath.bezierPathWithOvalInRect_(rect)
    radius = rect.size.height * CORNER
    return NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius)


def _drawn(draw):
    """An image drawn on demand at the screen's scale (sharp on Retina)."""
    return NSImage.imageWithSize_flipped_drawingHandler_(NSMakeSize(AVATAR_SIZE, AVATAR_SIZE), False, draw)


def letter_avatar(letter: str, rgb: tuple[float, float, float], circle: bool = True):
    """A white letter on a color: a circle for people, a rounded square for companies."""

    def draw(rect):
        NSColor.colorWithSRGBRed_green_blue_alpha_(*rgb, 1.0).setFill()
        _shape(rect, circle).fill()
        attrs = {
            NSFontAttributeName: NSFont.boldSystemFontOfSize_(rect.size.height * 0.5),
            NSForegroundColorAttributeName: NSColor.whiteColor(),
        }
        text = NSAttributedString.alloc().initWithString_attributes_(letter, attrs)
        size = text.size()
        text.drawAtPoint_(((rect.size.width - size.width) / 2, (rect.size.height - size.height) / 2))
        return True

    return _drawn(draw)


def clipped(image, circle: bool):
    """A photo or logo cut to the same shape as the letter avatars."""

    def draw(rect):
        _shape(rect, circle).addClip()
        image.drawInRect_(rect)
        return True

    return _drawn(draw)


def friendly_time(at: float) -> str:
    """'Today at 11:13' in the Mac's own language and 12/24-hour format."""
    formatter = NSDateFormatter.alloc().init()
    formatter.setDateStyle_(NSDateFormatterMediumStyle)
    formatter.setTimeStyle_(NSDateFormatterShortStyle)
    formatter.setDoesRelativeDateFormatting_(True)
    return formatter.stringFromDate_(NSDate.dateWithTimeIntervalSince1970_(at))


def _text_width(text: str, font) -> float:
    return NSAttributedString.alloc().initWithString_attributes_(text, {NSFontAttributeName: font}).size().width


def style_status_item(status_item, pieces: list[tuple[str, str]], separator: str, reserve: list[str] = ()) -> None:
    """Menu bar text with same-width digits (so changing numbers do not nudge the icons
    next to it) and the numbers near their limit in color.

    reserve: other texts that may appear here. The item is always as wide as the widest,
    so a switch to an account with a longer name does not push the other icons aside.
    """
    if not pieces:
        return
    colors = {"warn": NSColor.systemOrangeColor(), "critical": NSColor.systemRedColor()}
    font = NSFont.monospacedDigitSystemFontOfSize_weight_(NSFont.menuBarFontOfSize_(0).pointSize(), NSFontWeightRegular)
    title = NSMutableAttributedString.alloc().init()
    for index, (text, level) in enumerate(pieces):
        for part, color in ((separator if index else "", None), (text, colors.get(level))):
            title.appendAttributedString_(NSAttributedString.alloc().initWithString_attributes_(
                part, {NSFontAttributeName: font, NSForegroundColorAttributeName: color or NSColor.labelColor()}))
    width = title.size().width
    widest = max((_text_width(text, font) for text in reserve), default=0)
    if widest > width:
        space = _text_width(" ", font)
        title.appendAttributedString_(NSAttributedString.alloc().initWithString_attributes_(
            " ", {NSFontAttributeName: font, NSKernAttributeName: widest - width - space}))
    status_item.button().setAttributedTitle_(title)


def bar_icon(image):
    """A copy at menu bar size."""
    icon = image.copy()
    icon.setSize_(NSMakeSize(BAR_ICON_SIZE, BAR_ICON_SIZE))
    return icon


def bring_to_front() -> None:
    """A menu bar app is never frontmost, so its dialogs could open behind other windows."""
    NSApplication.sharedApplication().activateIgnoringOtherApps_(True)


def set_spoken_text(menu_item, text: str) -> None:
    """What VoiceOver reads for a custom-drawn row. Not the item's title: the menu's width
    is computed from that, even though a view covers it."""
    menu_item.setAccessibilityLabel_(text)
    menu_item.view().setAccessibilityLabel_(text)
