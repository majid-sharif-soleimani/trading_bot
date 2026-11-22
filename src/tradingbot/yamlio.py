"""YAML loading helpers shared by config loaders."""

from collections.abc import Callable
from decimal import Decimal, InvalidOperation

import yaml


def decimal_yaml_loader() -> type[yaml.SafeLoader]:
    """SafeLoader that parses YAML floats as Decimal from their source text.

    Non-finite or otherwise unparseable floats (.inf, .nan, 1:30.5) are rejected.
    """

    class _Loader(yaml.SafeLoader):
        pass

    def construct(loader: yaml.SafeLoader, node: yaml.Node) -> Decimal:
        assert isinstance(node, yaml.ScalarNode)
        text = str(node.value).replace("_", "")
        try:
            value = Decimal(text)
        except InvalidOperation:
            raise yaml.constructor.ConstructorError(
                None, None, f"invalid number {node.value!r}", node.start_mark
            ) from None
        if not value.is_finite():
            raise yaml.constructor.ConstructorError(
                None, None, f"non-finite number {node.value!r}", node.start_mark
            )
        return value

    construct_fn: Callable[[yaml.SafeLoader, yaml.Node], Decimal] = construct
    _Loader.add_constructor("tag:yaml.org,2002:float", construct_fn)
    return _Loader
