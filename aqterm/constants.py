#!/usr/bin/env python
# -*- coding: utf-8 -*-

# The engine also decodes output as UTF-8, whatever the locale of the application is
ENCODING = 'utf-8'

# VT100 Constants and masks
#
# The attributes of a cell are one 64-bit number:
#   Bits 0-23:  Background color, a number from 0 to 255, or 0xRRGGBB
#   Bits 24-47: Foreground color, the same
#   Bits 48-51: SGR1, SGR4, SGR7, SGR8
#   Bits 52-56: Free
#   Bit 57:     TEXT_END
#   Bits 58-59: SGR39, SGR49
#   Bits 60-61: BG_RGB, FG_RGB
#   Bit 62:     WRAPPED
#   Bit 63:     Never used, because the numbers are signed

# Color numbers
BG_MASK = 0xffffff
FG_SHIFT = 24
FG_MASK = 0xffffff << FG_SHIFT

#modesoff SGR0         Turn off character attributes          ^[[m
#modesoff SGR0         Turn off character attributes          ^[[0m
SGR0 = 0

#bold SGR1             Turn bold mode on                      ^[[1m
SGR1 = 1 << 48
#lowint SGR2           Turn low intensity mode on             ^[[2m
#underline SGR4        Turn underline mode on                 ^[[4m
SGR4 = 1 << 49
#blink SGR5            Turn blinking mode on                  ^[[5m
#reverse SGR7          Turn reverse video on                  ^[[7m
SGR7 = 1 << 50
#invisible SGR8        Turn invisible text mode on            ^[[8m
SGR8 = 1 << 51

# Marks the last cell of a row as text, so that its color does not fill the row: a resize
# moved the text to the right edge, or the text continued on a row that is gone. It is not
# visible outside the engine.
TEXT_END = 1 << 57

# Default foreground color
SGR39 = 1 << 58

# Default background color
SGR49 = 1 << 59

DEFAULTSGR = SGR39 | SGR49

# The color is 0xRRGGBB, not a number from 0 to 255
BG_RGB = 1 << 60
FG_RGB = 1 << 61

# Everything that belongs to one color
BACKGROUND = BG_MASK | BG_RGB | SGR49
FOREGROUND = FG_MASK | FG_RGB | SGR39

# Marks the last cell of a row that continues on the next row. It is not visible outside
# the engine. It must be higher than all other bits.
WRAPPED = 1 << 62

# Mouse buttons in reports to the program. A wheel step is a press without a release.
MOUSE_LEFT = 0
MOUSE_MIDDLE = 1
MOUSE_RIGHT = 2
MOUSE_NONE = 3   # only for movement without a button
MOUSE_WHEEL_UP = 64
MOUSE_WHEEL_DOWN = 65

# Keys that were held during a mouse event. They are added to the button.
MOUSE_SHIFT = 4
MOUSE_ALT = 8
MOUSE_CTRL = 16

# Keys that are held together with a special key, such as an arrow key. Unlike the numbers
# for the mouse, these are the ones that xterm uses for keys.
KEY_SHIFT = 1
KEY_ALT = 2
KEY_CTRL = 4
