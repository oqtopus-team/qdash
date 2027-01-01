import pytest

from qdash.datamodel.graph_node_id import GraphNodeKey, format_graph_node_id, parse_graph_node_id


@pytest.mark.parametrize(
    "key",
    [
        GraphNodeKey("task", None, "Rabi"),
        GraphNodeKey("call", None, "Rabi"),
        GraphNodeKey("call", "coarse", "Rabi"),
        GraphNodeKey("call", "constructor", '"quoted", é ラビ'),
    ],
)
def test_a_key_is_read_back_from_its_text(key: GraphNodeKey) -> None:
    assert parse_graph_node_id(format_graph_node_id(key)) == key


@pytest.mark.parametrize(
    "text", ["", "null", "{}", '["call",null,"a","b"]', '["task","s","a"]', '["call",null,3]']
)
def test_other_text_is_refused(text: str) -> None:
    with pytest.raises(ValueError, match="expected"):
        parse_graph_node_id(text)
