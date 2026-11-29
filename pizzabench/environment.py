"""Shared kitchen registry and tool errors."""

DEFAULT_REGISTRY = {
    "dough": ["regular", "wheat"],
    "sauce": ["tomato", "pesto"],
    "topping": [
        "pepperoni", "sausage", "mushroom", "olive", "onion", "bell_pepper",
        "pineapple", "anchovy", "bacon", "ham", "shrimp", "corn", "chicken",
        "basil", "tomato", "jalapeno", "garlic", "duck", "fig", "zucchini",
        "artichoke", "avocado", "eggplant", "truffle",
    ],
}
REGIONS = {"whole", "left", "right"}


class ToolError(ValueError):
    """An invalid call leaves the environment unchanged."""


__all__ = ["DEFAULT_REGISTRY", "REGIONS", "ToolError", "Pizza", "PizzaEnvironment", "replay", "topping_points"]


def __getattr__(name):
    if name in {"Pizza", "PizzaEnvironment", "replay", "topping_points"}:
        from legacy import pizza_environment_0_2

        return getattr(pizza_environment_0_2, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
