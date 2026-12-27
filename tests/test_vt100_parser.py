"""Tests of _Parser with a subclass that only records what the parser finds."""
import pytest

from aqterm.vt100 import _Parser


class Recorder(_Parser):
    STARTS = {
        '[': _Parser._esc_CSI,
        'P': _Parser._esc_DCS,
        'X': _Parser._esc_SOS,
        ']': _Parser._esc_OSC,
        '^': _Parser._esc_PM,
        '_': _Parser._esc_APC,
    }

    def __init__(self):
        super().__init__()
        self.calls = []

    def _print(self, char):
        self.calls.append(chr(char))

    def _execute(self, char):
        self.calls.append(('control', char))

    def _dispatch_esc(self, func):
        if func in self.STARTS:
            self.STARTS[func](self)
        else:
            self.calls.append(('esc', func))

    def _dispatch_csi(self, func, params):
        self.calls.append(('csi', func, params))


@pytest.fixture(params=['whole', 'bytewise'])
def parse(request):
    """Return the calls for some data, which is written at once or one byte at a time."""
    def parse(data):
        parser = Recorder()
        chunks = [data] if request.param == 'whole' else [bytes([byte]) for byte in data]
        for chunk in chunks:
            parser._feed(chunk)
        return parser.calls
    return parse


@pytest.mark.parametrize('data, expected', [
    (b'ab', ['a', 'b']),
    ('\u00e9\u6f22\U0001f600'.encode(), ['\u00e9', '\u6f22', '\U0001f600']),
    # An interrupted character, and a byte that never occurs in UTF-8
    (b'\xe6\xbca', ['?', 'a']),
    (b'\xffa', ['?', 'a']),
    (b'a\r\n\x0e\x0f\x00', ['a', *(('control', char) for char in (13, 10, 14, 15, 0))]),
])
def test_text(parse, data, expected):
    assert parse(data) == expected


@pytest.mark.parametrize('data, expected', [
    (b'\x1b7', ('esc', '7')),
    (b'\x1b(0', ('esc', '(0')),
    (b'\x1b[H', ('csi', 'H', '')),
    (b'\x1b[5;10H', ('csi', 'H', '5;10')),
    (b'\x1b[38:2::1:2:3m', ('csi', 'm', '38:2::1:2:3')),
    (b'\x1b[!p', ('csi', '!p', '')),
    (b'\x1b[2 q', ('csi', ' q', '2')),
    (b'\x1b[?25h', ('csi', 'h', '?25')),
    # ">" becomes a part of the name
    (b'\x1b[>c', ('csi', '>c', '')),
    # C1 characters are short forms of ESC and another character
    ('\x9b2A'.encode(), ('csi', 'A', '2')),
    ('\x84'.encode(), ('esc', 'D')),
])
def test_sequences(parse, data, expected):
    assert parse(data + b'x') == [expected, 'x']


@pytest.mark.parametrize('func', 'hlnc')
def test_private_sequences_that_are_passed_on(parse, func):
    assert parse(b'\x1b[?6' + func.encode()) == [('csi', func, '?6')]


@pytest.mark.parametrize('sequence', [b'\x1b[?1m', b'\x1b[=1s', b'\x1b[<1u'])
def test_other_private_sequences_are_ignored(parse, sequence):
    assert parse(sequence + b'x') == ['x']


@pytest.mark.parametrize('data, expected', [
    # A control character inside a sequence
    (b'\x1b[3\rC', [('control', 13), ('csi', 'C', '3')]),
    (b'\x1b[3\x0eC', [('control', 14), ('csi', 'C', '3')]),
    # CAN and SUB
    (b'\x1b[3\x18C', ['C']),
    (b'\x1b[3\x1aC', ['C']),
    # A new sequence
    (b'\x1b[3\x1b7C', [('esc', '7'), 'C']),
    (b'\x1b[3\x1b[4C', [('csi', 'C', '4')]),
])
def test_interrupted_sequences(parse, data, expected):
    assert parse(data) == expected


@pytest.mark.parametrize('start', [b'\x1b]', b'\x1bP', b'\x1bX', b'\x1b^', b'\x1b_', b'\xc2\x9d'])
@pytest.mark.parametrize('end, expected', [
    (b'\x07', ('control', 7)),
    (b'\r', ('control', 13)),
    (b'\x1b\\', ('esc', '\\')),
])
def test_strings_are_skipped(parse, start, end, expected):
    assert parse(start + '0;[1mt\u00eftle'.encode() + end + b'x') == [expected, 'x']


@pytest.mark.parametrize('length, expected', [
    (_Parser.MAX_SEQUENCE_LENGTH, [('csi', 'm', '1' * (_Parser.MAX_SEQUENCE_LENGTH - 1)), 'x']),
    (_Parser.MAX_SEQUENCE_LENGTH + 1, ['x']),
    (_Parser.MAX_SEQUENCE_LENGTH * 3, ['x']),
])
def test_length_of_sequences(parse, caplog, length, expected):
    caplog.set_level('DEBUG', logger='aqterm.vt100')
    assert parse(b'\x1b[' + b'1' * (length - 1) + b'mx') == expected
    assert len(caplog.records) == (length > _Parser.MAX_SEQUENCE_LENGTH)


@pytest.mark.parametrize('data', [b'ab', b'ab\x1b[1m', b'ab\x1b]0;title\x1b\\'])
def test_last_character_is_kept_for_repeating(data):
    parser = Recorder()
    parser._feed(data)
    assert parser.vt100_lastchar == ord('b')


@pytest.mark.parametrize('params, defaults, expected', [
    ('', [1], [1]),
    ('5', [1], [5]),
    (';7', [1, 1], [1, 7]),
    ('3;4;5', [1], [3, 4, 5]),
    ('3:4', [1], [1]),
])
def test_numeric_parameters(params, defaults, expected):
    assert _Parser()._vt100_parse_params(params, defaults) == expected


@pytest.mark.parametrize('params, defaults, expected', [
    ('', ['0'], ['0']),
    ('1;;4:3', [], ['1', '', '4:3']),
    ('?1;25', [], ['?1', '?25']),
])
def test_text_parameters(params, defaults, expected):
    assert _Parser()._vt100_parse_params(params, defaults, False) == expected


@pytest.mark.parametrize('data', [b'a', b'\r', b'\x1b7'])
def test_subclasses_must_define_the_methods(data):
    with pytest.raises(NotImplementedError):
        _Parser()._feed(data)


def test_subclasses_must_define_the_method_for_control_sequences():
    parser = _Parser()
    parser._esc_CSI()
    with pytest.raises(NotImplementedError):
        parser._feed(b'H')
