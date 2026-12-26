#!/usr/bin/env python
# -*- coding: utf-8 -*-

# The engine also decodes output as UTF-8, whatever the locale of the application is
ENCODING = 'utf-8'

# VT100 Constants and masks

#modesoff SGR0         Turn off character attributes          ^[[m
#modesoff SGR0         Turn off character attributes          ^[[0m
SGR0 = 0x00000000

#bold SGR1             Turn bold mode on                      ^[[1m
SGR1 = 0x00010000
#lowint SGR2           Turn low intensity mode on             ^[[2m
#underline SGR4        Turn underline mode on                 ^[[4m
SGR4 = 0x00020000
#blink SGR5            Turn blinking mode on                  ^[[5m
#reverse SGR7          Turn reverse video on                  ^[[7m
SGR7 = 0x00040000
#invisible SGR8        Turn invisible text mode on            ^[[8m
SGR8 = 0x00080000

# Marks the last cell of a row as text, so that its color does not fill the row: a resize
# moved the text to the right edge, or the text continued on a row that is gone. It is not
# visible outside the engine.
TEXT_END = 0x01000000

# Default foreground color
SGR39 = 0x10000000

# Default background color
SGR49 = 0x20000000

DEFAULTSGR = SGR39 | SGR49

# Marks the last cell of a row that continues on the next row. It is not visible outside
# the engine. It must be higher than all other bits.
WRAPPED = 0x40000000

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
