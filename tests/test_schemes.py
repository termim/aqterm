import configparser

import pytest
from qtpy import QtGui

from aqterm.colortrans import SHORT2RGB_DICT
from aqterm.schemes import ColorScheme

# Two schemes have the same description, so use the names of the files
SCHEME_FILES = dict(ColorScheme.list_schemes())


@pytest.fixture(params=['default', *sorted(SCHEME_FILES)])
def scheme(request):
    if request.param == 'default':
        return ColorScheme.default()
    return ColorScheme.load_schema(SCHEME_FILES[request.param])


def rgb(color):
    return color.getRgb()[:3]


def palette(index):
    return rgb(QtGui.QColor('#' + SHORT2RGB_DICT[index]))


def test_default_scheme_uses_the_palette():
    scheme = ColorScheme.default()
    for index in range(8):
        assert rgb(scheme.color(index)) == palette(index)
        assert rgb(scheme.color(index, intense=True)) == palette(index + 8)


@pytest.mark.parametrize('name', sorted(SCHEME_FILES))
def test_basic_colors_come_from_the_file(name):
    config = configparser.RawConfigParser()
    config.read(SCHEME_FILES[name])
    scheme = ColorScheme.load_schema(SCHEME_FILES[name])
    for index in range(8):
        for section, intense in ((f'Color{index}', False), (f'Color{index}Intense', True)):
            value = config.get(section, 'Color')
            if value.startswith('#'):
                expected = tuple(bytes.fromhex(value[1:]))
            else:
                expected = tuple(int(n) for n in value.split(','))
            assert rgb(scheme.color(index, intense=intense)) == expected


def test_breeze_default_colors():
    scheme = ColorScheme.load_schema(SCHEME_FILES['Breeze'])
    assert scheme.name == 'Breeze'
    assert rgb(scheme.foreground()) == (252, 252, 252)
    assert rgb(scheme.foreground(intense=True)) == (61, 174, 233)
    assert rgb(scheme.background()) == (35, 38, 39)
    assert rgb(scheme.background(intense=True)) == (0, 0, 0)


@pytest.mark.parametrize('intense', [False, True])
def test_bright_colors_are_the_intense_basic_colors(scheme, intense):
    for index in range(8):
        expected = rgb(scheme.color(index, intense=True))
        assert rgb(scheme.color(index + 8, intense=intense)) == expected


@pytest.mark.parametrize('intense', [False, True])
def test_other_colors_come_from_the_palette(scheme, intense):
    for index in range(16, 256):
        assert rgb(scheme.color(index, intense=intense)) == palette(index)


@pytest.mark.parametrize('intense', [False, True])
def test_setting_a_bright_color_keeps_the_default_colors(scheme, intense):
    def default_colors():
        return [rgb(color(intense=bold)) for color in (scheme.foreground, scheme.background)
                for bold in (False, True)]

    before = default_colors()
    for index in range(8, 16):
        color = QtGui.QColor(index, 20, 30)
        scheme.setColor(index, color, intense=intense)
        assert rgb(scheme.color(index - 8, intense=True)) == rgb(color)
    assert default_colors() == before
