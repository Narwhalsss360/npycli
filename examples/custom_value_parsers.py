from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from contextlib import ExitStack
from enum import Enum, Flag, auto
from functools import wraps
from io import IOBase
from types import GenericAlias
from typing import IO, Any, Literal, Self, get_args, get_origin, override

from npycli import Command, CommandParameter, ValueParsers
from npycli.errors import ParsingError
from npycli.parameters import CommandParameterArgumentType
from npycli.parsing import (
    create_enum_parser,
    create_literal_parser,
    parse_argument_value_with_hooks,
)

type Identity[T] = T


def identity_value_parser(
    entry: str,
    argument_type: CommandParameterArgumentType,
    parameter: CommandParameter,
    value_parsers: ValueParsers,
) -> Any:
    if not isinstance(argument_type, GenericAlias):
        raise ParsingError(
            entry, "Identity value parser used incorrectly, must specify an argument."
        )

    if len(args := get_args(argument_type)) != 1:
        raise TypeError("Invalid use of Identity, an argument must be present.")

    return parse_argument_value_with_hooks(
        CommandParameter.build(
            parameter.name, parameter.kind, args[0], parameter.default
        ),
        entry,
        value_parsers,
    )


class LevelEnum(Enum):
    first = 1
    second = auto()
    third = auto()
    last = auto()


type FlagParse[T: Flag] = T


def flag_value_parser(
    entry: str,
    argument_type: CommandParameterArgumentType,
    parameter: CommandParameter,
    _value_parsers: ValueParsers,
) -> Flag:
    if get_origin(argument_type) is not FlagParse:
        raise TypeError(
            f"Cannot use {flag_value_parser} for {argument_type}; origin is not {FlagParse}."
        )

    if len(args := get_args(argument_type)) != 1:
        raise TypeError(
            f"Invalid use of {FlagParse}, the argument must be a subclass of {Flag}."
        )
    if not issubclass(arg := args[0], Flag):
        raise TypeError(
            f"Invalid use of {FlagParse}, the argument must be a subclass of {Flag}."
        )

    try:
        return arg(entry)
    except ValueError:
        pass

    try:
        return arg[entry]
    except KeyError:
        raise ParsingError(
            entry,
            f"Could not parse `{entry}` as one of the flags of {parameter.argument_types}",
        )


class Permission(Flag):
    none = 0
    read = auto()
    write = auto()
    execute = auto()
    delete = auto()

    editor = read | write
    admin = read | write | execute | delete


class FileArgumentMode(ABC):
    @classmethod
    @abstractmethod
    def mode(cls: type[Self]) -> str: ...


class ReadMode(FileArgumentMode):
    @override
    @classmethod
    def mode(cls: type[Self]) -> str:
        return "r"


class WriteMode(FileArgumentMode):
    @override
    @classmethod
    def mode(cls: type[Self]) -> str:
        return "w"


class FileArgumentEncoding(ABC):
    @classmethod
    @abstractmethod
    def encoding(cls: type[Self]) -> str: ...


class UTF8Encoding(FileArgumentEncoding):
    @override
    @classmethod
    def encoding(cls: type[Self]) -> str:
        return "utf-8"


type FileArgument[Mode: FileArgumentMode, Encoding: FileArgumentEncoding] = IO[Any]


def file_argument_parser(
    entry: str,
    argument_type: CommandParameterArgumentType,
    _parameter: CommandParameter,
    _value_parsers: ValueParsers,
) -> IO[Any]:
    if get_origin(argument_type) is not FileArgument:
        raise TypeError(
            f"Cannot use {file_argument_parser} for {argument_type}; origin is not {FileArgument}."
        )

    if (
        len(args := get_args(argument_type)) != 2
        or not issubclass(Mode := args[0], FileArgumentMode)
        or args[0] is FileArgumentMode
        or not issubclass(Encoding := args[1], FileArgumentEncoding)
        or args[1] is FileArgumentEncoding
    ):
        raise TypeError(
            f"Invalid use of {FileArgument}, the argument must be a str which is a file open mode."
        )

    return open(entry, Mode.mode(), encoding=Encoding.encoding())


def io_function_context[**P, R]() -> Callable[[Callable[P, R]], Callable[P, R]]:
    def decorator(func: Callable[P, R]) -> Callable[P, R]:
        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            with ExitStack() as stack:
                _results = [
                    stack.enter_context(file)
                    for file in (*args, *kwargs.values())
                    if isinstance(file, IOBase)
                ]
                return func(*args, **kwargs)

        return wrapper

    return decorator


type CustomLiteralString = Literal["json", "yaml", "text"]


type BoundedNumber[LowerBound: int | float, UpperBound: int | float] = float


def bounded_number_value_parser(entry: str, argument_type: CommandParameterArgumentType, parameter: CommandParameter, value_parsers: ValueParsers) -> float:
    if get_origin(argument_type) is not BoundedNumber:
        raise TypeError(
            f"Cannot use {bounded_number_value_parser} for {argument_type}; origin is not {BoundedNumber}."
        )

    if (
        len(args := get_args(argument_type)) != 2
        or get_origin(args[0]) is not Literal
        or not isinstance(lower := get_args(args[0])[0], (int, float))
        or get_origin(args[1]) is not Literal
        or not isinstance(upper := get_args(args[1])[0], (int, float))
    ):
        raise TypeError(
            f"Invalid use of {BoundedNumber}, the 2 arguments must be the lower and upper bound Literals."
        )

    return min(max(lower, float(entry)), upper)


@io_function_context()
def func(
    x: Identity[int],
    y: Identity[Identity[Identity[int | str]]],
    level: Identity[LevelEnum],
    permission: FlagParse[Permission],
    bounded: BoundedNumber[Literal[1], Literal[2]],
    literal_string: CustomLiteralString,
    readfile: FileArgument[ReadMode, UTF8Encoding],
    outfile: FileArgument[WriteMode, UTF8Encoding],
) -> str:
    outfile.write(readfile.read())
    return f"{x}; {y}; {level}; {permission}; {bounded}; {literal_string};\n{readfile.read()};\n{outfile.name=};"


def main() -> None:
    command = Command.create(func)
    print(command)
    print(
        command(
            ("1", "a", "second", "write", "2.5", "text", "README.md", "README.gitignore.md"),
            {
                Identity: identity_value_parser,
                LevelEnum: create_enum_parser(LevelEnum),
                FlagParse: flag_value_parser,
                FileArgument: file_argument_parser,
                CustomLiteralString: create_literal_parser(CustomLiteralString),
                BoundedNumber: bounded_number_value_parser
            },
        )
    )


if __name__ == "__main__":
    main()
