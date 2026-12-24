"""Custom AppKit views for menu rows that plain NSMenuItems cannot express."""

import objc
from AppKit import (
    NSBezierPath,
    NSButton,
    NSColor,
    NSFont,
    NSFontAttributeName,
    NSForegroundColorAttributeName,
    NSImage,
    NSMakeRect,
    NSMakeSize,
    NSTextField,
    NSView,
    NSViewMinXMargin,
    NSViewWidthSizable,
)
from Foundation import NSAttributedString, NSObject

HEADER_WIDTH = 280
HEADER_HEIGHT = 22
LEFT_INSET = 14  # lines up with the text of standard menu items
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
    """NSMenu delegate that calls back when the menu is about to open."""

    def initWithCallback_(self, callback):
        self = objc.super(MenuOpenDelegate, self).init()
        if self is None:
            return None
        self._callback = callback
        return self

    def menuWillOpen_(self, _menu):
        self._callback()


def section_header(title: str, on_refresh=None) -> NSView:
    """Section title on the left and, optionally, a refresh button on the right.

    The view stretches to the menu's width (NSViewWidthSizable) and the button stays
    pinned to the right edge (NSViewMinXMargin).
    """
    view = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, HEADER_WIDTH, HEADER_HEIGHT))
    view.setAutoresizingMask_(NSViewWidthSizable)

    label = NSTextField.labelWithString_(title)
    label.setFont_(NSFont.boldSystemFontOfSize_(NSFont.smallSystemFontSize()))
    label.setTextColor_(NSColor.secondaryLabelColor())
    label.sizeToFit()
    label_height = label.frame().size.height
    label.setFrameOrigin_((LEFT_INSET, (HEADER_HEIGHT - label_height) / 2))
    view.addSubview_(label)

    if on_refresh is not None:
        x = HEADER_WIDTH - BUTTON_SIZE - 10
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
    return view


def symbol(name: str, description: str):
    """A template SF Symbol image for a menu item, or None on systems without it."""
    image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, description)
    if image is not None:
        image.setTemplate_(True)
    return image


AVATAR_SIZE = 16


def letter_avatar(letter: str, rgb: tuple[float, float, float]):
    """A filled circle with a white letter, redrawn at the screen's scale (sharp on Retina)."""

    def draw(rect):
        NSColor.colorWithSRGBRed_green_blue_alpha_(*rgb, 1.0).setFill()
        NSBezierPath.bezierPathWithOvalInRect_(rect).fill()
        attrs = {
            NSFontAttributeName: NSFont.boldSystemFontOfSize_(rect.size.height * 0.56),
            NSForegroundColorAttributeName: NSColor.whiteColor(),
        }
        text = NSAttributedString.alloc().initWithString_attributes_(letter, attrs)
        size = text.size()
        text.drawAtPoint_(((rect.size.width - size.width) / 2, (rect.size.height - size.height) / 2))
        return True

    return NSImage.imageWithSize_flipped_drawingHandler_(NSMakeSize(AVATAR_SIZE, AVATAR_SIZE), False, draw)


def circular(image):
    """Clip a photo to the same circle as the letter avatars."""

    def draw(rect):
        NSBezierPath.bezierPathWithOvalInRect_(rect).addClip()
        image.drawInRect_(rect)
        return True

    return NSImage.imageWithSize_flipped_drawingHandler_(NSMakeSize(AVATAR_SIZE, AVATAR_SIZE), False, draw)
