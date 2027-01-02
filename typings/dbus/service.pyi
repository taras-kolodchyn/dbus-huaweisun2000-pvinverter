from typing import Any, Callable, TypeVar

F = TypeVar("F", bound=Callable[..., Any])

def method(interface: str, **options: str) -> Callable[[F], F]: ...
