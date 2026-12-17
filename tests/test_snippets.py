import pytest

from parabola.snippets import expand_snippet


@pytest.mark.parametrize(("source", "value", "expected"), [
    (r"${TM_FILENAME/(.*)\.[^.]+$/${1:/pascalcase}/}", "my_widget.py", "MyWidget"),
    (r"${TM_FILENAME/^(.*)\/(.+)$/${2:/camelcase} in $1/}", "src/My_widget", "myWidget in src"),
    (r"${TM_FILENAME/(foo)/[$0:${1:/downcase}]/gi}", "FOO Foo", "[FOO:foo] [Foo:foo]"),
    (r"${TM_FILENAME/a/\$\//gi}", "Aa", "$/$/"),
    (r"${TM_FILENAME/^x$/yes/gm}", "x\nx\nz", "yes\nyes\nz"),
    (r"${TM_FILENAME/(a.b)/${1:/capitalize}/s}", "a\nb", "A\nb"),
    (r"${TM_FILENAME/(.+)/${1:/snakecase} ${1:/kebabcase}/}", "HTTPServer onDisk", "httpserver_on_disk http-server-on-disk"),
    (r"${TM_FILENAME/^(a)?(b)?$/${1:+A}${2:?B:C}${3:-D}${3:E}/}", "b", "BDE"),
    (r"${TM_FILENAME/^(a)?(b)?$/${1:+A}${2:?B:C}${3:-D}${3:E}/}", "x", "CDE"),
    (r"${TM_FILENAME/foo/bar/}", "unchanged", "unchanged"),
])
def test_snippet_variable_transform_formats(source, value, expected):
    assert expand_snippet(source, {"TM_FILENAME": value}) == (expected, [])


@pytest.mark.parametrize(("source", "message"), [
    (r"${1/(/$1/}", "Invalid snippet regex"),
    (r"${1/a/$0/gg}", "Invalid snippet regex options"),
    (r"${1/(a)/${1:?one}/}", "needs an else branch"),
    (r"${1/a/${0:/unknown}/}", "Unknown snippet case modifier"),
    (r"${1/a/b", "Unclosed snippet transformation"),
])
def test_malformed_snippet_transforms_report_a_value_error(source, message):
    with pytest.raises(ValueError, match=message):
        expand_snippet(source, {})
