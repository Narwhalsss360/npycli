from __future__ import annotations

from collections.abc import Callable, Sequence
from enum import Enum
from types import GenericAlias, NoneType, UnionType
from typing import Any, ClassVar, Literal, TypeAliasType, get_args, get_origin

from npycli.errors import MissingKeywordArgumentValueError, ParsingError
from npycli.parameters import (
    CONTAINER_TYPES,
    CommandParameter,
    CommandParameterArgumentType,
    ContainerTypes,
    ParameterKind,
)

type ValueParser = Callable[
    [str, CommandParameterArgumentType, CommandParameter, ValueParsers], Any
]

type ValueParsers = dict[CommandParameterArgumentType, ValueParser]


def create_literal_parser(
    literal_type: TypeAliasType | UnionType,
) -> ValueParser:
    """Create a parser which parses a string as either a one of str or int literals in the generic type alias of Literal"""

    if isinstance(literal_type, TypeAliasType):
        return create_literal_parser(literal_type.__value__)

    if get_origin(literal_type) != Literal:
        raise TypeError("Argument must be of origin 'Literal'")

    if not all(isinstance(t, (int, str)) for t in get_args(literal_type)):
        raise TypeError("Only supported arguments of 'Literal' are str and int.")

    def parser(
        s: str,
        argument_type: CommandParameterArgumentType,
        parameter: CommandParameter,
        value_parsers: ValueParsers,
    ) -> Any:
        for literal_value in get_args(literal_type):
            if isinstance(literal_value, str):
                if s == literal_value:
                    return literal_value
            else:
                assert isinstance(literal_value, int)
                if int(s) == literal_value:
                    return literal_value
        raise ValueError(f"{s} was not one of {get_args(literal_type)!r}")

    return parser


def create_enum_parser[T](enum_type: type[T]) -> ValueParser:
    """Creates a parser which parses a string into an enum, by either value, and if fails, key."""

    assert issubclass(enum_type, Enum)

    def parser(
        s: str,
        argument_type: CommandParameterArgumentType,
        parameter: CommandParameter,
        parsers: ValueParsers,
    ) -> T:
        try:
            return enum_type(s)
        except ValueError:
            return enum_type[s]

    return parser


def default_pre_parse_hook(s: str) -> str:
    return s


def default_post_parse_hook(value: Any) -> Any:
    return value


def default_err_parse_hook(_: str, exc: Exception) -> Any | Exception:
    return exc


def parse_argument_value_with_hooks(
    parameter: CommandParameter,
    entry: str,
    value_parsers: ValueParsers,
) -> Any:
    """Parse an entry to a CommandParameter argument using the specified parsers."""

    pre: Callable[[str], str] = default_pre_parse_hook
    post: Callable[[Any], Any] = default_post_parse_hook
    err: Callable[[str, Exception], Any | Exception] = default_err_parse_hook
    if parameter.parse_hooks:
        pre = parameter.parse_hooks.pre or pre
        post = parameter.parse_hooks.post or post
        err = parameter.parse_hooks.err or err

    parsed: Any = CommandParameterParser.UNPARSED
    entry = pre(entry)
    last_exception: Exception | None = None
    for ith_type, parameter_type in enumerate(parameter.argument_types):
        if (
            parameter_type in CONTAINER_TYPES
            and (item_types := parameter.item_types) is not None
        ):
            inner_types: tuple[CommandParameterArgumentType, ...] = item_types
        else:
            inner_types: tuple[CommandParameterArgumentType, ...] = (parameter_type,)

        for ith_inner_type, inner_type in enumerate(inner_types):
            parser: ValueParser
            if inner_type in value_parsers:
                parser = value_parsers[inner_type]
            elif isinstance(inner_type, (TypeAliasType, GenericAlias)):
                if inner_type in value_parsers:
                    parser = value_parsers[inner_type]
                elif (origin := get_origin(inner_type)) and origin in value_parsers:
                    parser = value_parsers[origin]
                else:
                    continue
            else:
                if inner_type is NoneType:
                    continue

                def init(
                    entry: str,
                    argument_type: CommandParameterArgumentType,
                    parameter: CommandParameter,
                    parsers: ValueParsers,
                    inner_type: type = inner_type,
                ) -> Any:
                    return inner_type(entry)

                parser = init

            try:
                parsed = parser(entry, inner_type, parameter, value_parsers)
                break
            except (ParsingError, TypeError, ValueError, RuntimeError) as exc:
                last_exception = exc
                if not isinstance(handled := err(entry, exc), Exception):
                    parsed = handled
                    break
                if (
                    ith_type != len(parameter.argument_types) - 1
                    or ith_inner_type != len(inner_types) - 1
                ):
                    continue

                parsing_error = ParsingError(
                    entry,
                    f"Parse resolution exhausted: {entry} as {parameter.argument_types}",
                )
                if isinstance(
                    handled := err(entry, parsing_error),
                    Exception,
                ):
                    if handled is parsing_error:
                        raise parsing_error from exc

                    if handled is exc:
                        raise
                    else:
                        raise handled

                parsed = handled
                break

        if parsed is not CommandParameterParser.UNPARSED:
            break

    if parsed is CommandParameterParser.UNPARSED:
        raise ParsingError(
            entry,
            f"Parse resolution exhausted: {entry} as {parameter.argument_types}.{f' Last error: {type(last_exception).__name__}: {last_exception.args}' if last_exception is not None else ''}",
            last_exception=last_exception,
        )

    return post(parsed)


def add_item_value_to_container_type_argument_value(
    container_type: type[ContainerTypes], current: ContainerTypes | None, parsed: Any
) -> ContainerTypes:
    if container_type is list:
        if current is None:
            return [parsed]
        assert isinstance(current, list)
        current.append(parsed)
        return current
    elif container_type is tuple:
        if current is None:
            return (parsed,)
        assert isinstance(current, tuple)
        return current + (parsed,)
    else:
        raise ValueError(f"'container_type' must be of either {CONTAINER_TYPES}")


class CommandParameterParser:
    """The class which parses entry tokens.
    The keyword_prefix is the prefix for arguments supplied by name, by default, '--'. Ex. "--key value"
    The argument_separator is the entry, which if exists, separates positional/keyword arguments and positional only arguments, by default, "--", Ex. "pos1 --key1 value1 -- --not-a-key positional-value"
    The char_keyword_prefix is the single character prefix for single character keywords.

    The parse method takes in a Sequence of CommandParameters, and it's return value are (args, kwargs) tuple.
    """

    class UnparsedSentinelType:
        """A type that represents a sentinel type that a parameter parse may use to represent an unparsed value, and therefore, is unparsable."""

        __slots__ = ()

        def __repr__(self) -> str:
            return "<Unparsed Value Sentinel>"

        def __setattr__(self, name: str, value: Any):
            raise AttributeError("This sentinel instance is immutable.")

        def __delattr__(self, name: str):
            raise AttributeError("This sentinel instances is immutable.")

        def __copy__(self):
            return self

        def __deepcopy__(self, memo: Any):
            return self

    UNPARSED: ClassVar[UnparsedSentinelType] = UnparsedSentinelType()
    DEFAULT_KEYWORD_PREFIX: ClassVar[str] = "--"
    DEFAULT_CHAR_KEYWORD_PREFIX: ClassVar[str | None] = "-"
    DEFAULT_ARGUMENT_SEPARATOR: ClassVar[str] = DEFAULT_KEYWORD_PREFIX

    class Context:
        def __init__(self, parameters: Sequence[CommandParameter]) -> None:
            self.arguments: list[Any] = []
            self.keyword_arguments: dict[str, Any] = {}
            self.var_args: CommandParameter | None = next(
                filter(lambda p: p.kind == ParameterKind.VAR_POSITIONAL, parameters),
                None,
            )
            self.var_args_index: int = (
                -1 if self.var_args is None else parameters.index(self.var_args)
            )
            self.var_kwargs: CommandParameter | None = next(
                filter(lambda p: p.kind == ParameterKind.VAR_KEYWORD, parameters), None
            )
            self.keyword_parameter: CommandParameter | None = None
            self.var_kwarg: str | None = None
            self.no_keywords: bool = False

    def __init__(
        self,
        keyword_prefix: str = DEFAULT_KEYWORD_PREFIX,
        argument_separator: str = DEFAULT_ARGUMENT_SEPARATOR,
        value_parsers: ValueParsers | None = None,
        char_keyword_prefix: str | None = DEFAULT_CHAR_KEYWORD_PREFIX,
    ) -> None:
        if not keyword_prefix:
            raise ValueError("'keyword_prefix' must be a non-empty string")
        if char_keyword_prefix is not None:
            if len(char_keyword_prefix) != 1:
                raise ValueError(
                    "'char_keyword_prefix' must be a single character or None."
                )
            if char_keyword_prefix == keyword_prefix:
                raise ValueError(
                    "'char_keyword_prefix' cannot be identical to 'keyword_prefix'"
                )

        self.keyword_prefix: str = keyword_prefix
        self.char_keyword_prefix: str | None = char_keyword_prefix
        self.argument_separator: str = argument_separator
        self.value_parsers: ValueParsers = value_parsers or {}

    def _validate_no_pending_value(
        self, context: CommandParameterParser.Context
    ) -> None:
        if context.keyword_parameter is not None:
            raise MissingKeywordArgumentValueError(
                context.keyword_parameter.name,
                f"'{context.keyword_parameter.name}' is missing a value",
            )

        if context.var_kwarg is not None:
            assert context.var_kwargs is not None, (
                "'var_kwarg' may one be None if 'var_kwargs' is not None"
            )
            if bool in context.var_kwargs.argument_types:
                context.keyword_arguments[context.var_kwarg] = True
            else:
                raise MissingKeywordArgumentValueError(
                    context.var_kwarg, f"'{context.var_kwarg}' is missing a value."
                )

    def _apply_keyword(
        self,
        context: CommandParameterParser.Context,
        parameters: Sequence[CommandParameter],
        keyword: str,
        bypass_parse: bool,
        entry: str,
        is_last_entry: bool,
        single_char: bool,
    ) -> None:
        context.keyword_parameter = next(
            filter(
                lambda p: (
                    keyword in p.names
                    and ((len(keyword) == 1) if single_char else (len(keyword) > 1))
                ),
                parameters,
            ),
            None,
        )
        if context.keyword_parameter is not None:
            if context.keyword_parameter.kind == ParameterKind.POSITIONAL_ONLY:
                raise ParsingError(
                    context.keyword_parameter.name,
                    f"The argument '{context.keyword_parameter.name}' is positional only",
                )
            elif (
                context.keyword_parameter.kind == ParameterKind.POSITIONAL_OR_KEYWORD
                and parameters.index(context.keyword_parameter) < len(context.arguments)
            ):
                raise ParsingError(
                    context.keyword_parameter.name,
                    f"'{context.keyword_parameter.name}' was already specified positionally",
                )

            if context.keyword_parameter.argument_types[0] is bool:
                context.keyword_arguments[context.keyword_parameter.private_name] = (
                    not context.keyword_parameter.default is True
                )
                context.keyword_parameter = None
        else:
            if context.var_kwargs is not None:
                if bool in context.var_kwargs.argument_types and is_last_entry:
                    context.keyword_arguments[keyword] = True
                else:
                    context.var_kwarg = keyword
            elif bypass_parse:
                context.arguments.append(entry)
            else:
                raise ParsingError(keyword, f"'{keyword}' is not a keyword parameter")

    def _next_keyword(
        self,
        context: CommandParameterParser.Context,
        parameters: Sequence[CommandParameter],
        bypass_parse: bool,
        entries: Sequence[str],
        i: int,
    ) -> None:
        self._validate_no_pending_value(context)
        entry: str = entries[i]
        keyword = entry[len(self.keyword_prefix) :]
        is_last_entry: bool = i == len(entries) - 1
        self._apply_keyword(
            context, parameters, keyword, bypass_parse, entry, is_last_entry, False
        )

    def _next_char_keywords(
        self,
        context: CommandParameterParser.Context,
        parameters: Sequence[CommandParameter],
        bypass_parse: bool,
        entries: Sequence[str],
        i: int,
    ) -> None:
        assert self.char_keyword_prefix is not None
        self._validate_no_pending_value(context)

        entry: str = entries[i]
        chars = entry[1:]
        is_last_entry = i == len(entries) - 1

        resolved_params: list[CommandParameter] = []
        for i, character in enumerate(chars):
            parameter = next(
                (
                    parameter
                    for parameter in parameters
                    if character in parameter.names and len(character) == 1
                ),
                None,
            )
            if parameter is None:
                if bypass_parse and context.var_kwargs is None:
                    context.arguments.append(entry)
                    return

                if context.var_kwargs is not None:
                    for flag_character in chars[:-1]:
                        parameter = next(
                            (
                                parameter
                                for parameter in parameters
                                if character in parameter.names and len(character) == 1
                            ),
                            None,
                        )
                        default = parameter.default if parameter is not None else CommandParameter.empty
                        context.keyword_arguments[flag_character] = default is False

                    character = chars[-1]
                    if bool in context.var_kwargs.argument_types and is_last_entry:
                        context.keyword_arguments[character] = True
                    else:
                        context.var_kwarg = character
                    return
                raise ParsingError(
                    character, f"'{character}' is not a keyword parameter"
                )
            resolved_params.append(parameter)

        for index, (character, parameter) in enumerate(zip(chars, resolved_params)):
            is_last_char = index == len(chars) - 1
            if parameter.kind == ParameterKind.POSITIONAL_ONLY:
                raise ParsingError(parameter.name, "This argument is positional only")
            if (
                parameter.kind == ParameterKind.POSITIONAL_OR_KEYWORD
                and parameters.index(parameter) < len(context.arguments)
            ):
                raise ParsingError(
                    parameter.name,
                    f"'{parameter.name}' was already specified positionally",
                )

            if parameter.argument_types[0] is bool:
                context.keyword_arguments[parameter.private_name] = True
            elif is_last_char:
                context.keyword_parameter = parameter
            else:
                raise MissingKeywordArgumentValueError(
                    parameter.name, f"'{parameter.name}' is missing a value"
                )

    def _next_keyword_value(
        self,
        context: CommandParameterParser.Context,
        entries: Sequence[str],
        i: int,
    ) -> None:
        assert context.keyword_parameter is not None
        assert isinstance(context.keyword_parameter, CommandParameter)

        entry: str = entries[i]
        if (container_type := context.keyword_parameter.container_type) is not None:
            context.keyword_arguments[context.keyword_parameter.private_name] = (
                add_item_value_to_container_type_argument_value(
                    container_type,
                    context.keyword_arguments.get(
                        context.keyword_parameter.private_name, None
                    ),
                    parse_argument_value_with_hooks(
                        context.keyword_parameter, entry, self.value_parsers
                    ),
                )
            )
        elif context.keyword_parameter.kind == ParameterKind.VAR_POSITIONAL:
            if len(context.arguments) <= context.var_args_index:
                raise ParsingError(
                    entry,
                    "Cannot provide variable positional argument before positional-only and positional-or-keyword parameters.",
                )
            context.arguments.append(
                parse_argument_value_with_hooks(
                    context.keyword_parameter, entry, self.value_parsers
                )
            )
        else:
            context.keyword_arguments[context.keyword_parameter.private_name] = (
                parse_argument_value_with_hooks(
                    context.keyword_parameter, entry, self.value_parsers
                )
            )

        context.keyword_parameter = None

    def _next_var_kwarg_value(
        self,
        context: CommandParameterParser.Context,
        entries: Sequence[str],
        i: int,
    ) -> None:
        assert context.var_kwarg is not None
        assert context.var_kwargs is not None, (
            "'var_kwarg' may only be not None if 'var_kwargs' is not None"
        )

        entry: str = entries[i]
        if (container_type := context.var_kwargs.container_type) is not None:
            if context.var_kwarg not in context.keyword_arguments:
                context.keyword_arguments[context.var_kwarg] = container_type()
            context.keyword_arguments[context.var_kwarg] = (
                add_item_value_to_container_type_argument_value(
                    container_type,
                    context.keyword_arguments[context.var_kwarg],
                    parse_argument_value_with_hooks(
                        context.var_kwargs, entry, self.value_parsers
                    ),
                )
            )
        else:
            context.keyword_arguments[context.var_kwarg] = (
                parse_argument_value_with_hooks(
                    context.var_kwargs, entry, self.value_parsers
                )
            )
        context.var_kwarg = None

    @staticmethod
    def _validate(
        context: CommandParameterParser.Context,
        parameters: Sequence[CommandParameter],
    ) -> None:
        required_positionals: int = 0
        for i, parameter in enumerate(parameters):
            if parameter.kind == ParameterKind.POSITIONAL_ONLY:
                if parameter.default == parameter.empty and len(context.arguments) <= i:
                    raise ParsingError(
                        parameter.name,
                        f"Missing required positional '{parameter.name}'",
                    )
                continue

            if parameter.kind == ParameterKind.POSITIONAL_OR_KEYWORD:
                if parameter.default != parameter.empty:
                    continue
                if len(context.arguments) > i:
                    continue
                if parameter.private_name not in context.keyword_arguments:
                    raise ParsingError(
                        parameter.name,
                        f"Missing required keyword/positional '{parameter.name}'",
                    )
            if parameter.default != parameter.empty or parameter.kind in (
                ParameterKind.VAR_POSITIONAL,
                ParameterKind.VAR_KEYWORD,
            ):
                continue

            if parameter.private_name not in context.keyword_arguments:
                raise ParsingError(
                    parameter.name, f"Missing required keyword '{parameter.name}'"
                )

        if len(context.arguments) < required_positionals:
            raise ParsingError(
                parameters[len(context.arguments)].name,
                f"Missing required positional '{parameters[len(context.arguments)].name}'",
            )

    def parse(
        self, parameters: Sequence[CommandParameter], entries: Sequence[str]
    ) -> tuple[list[Any], dict[str, Any]]:
        context: CommandParameterParser.Context = CommandParameterParser.Context(
            parameters
        )

        for i, entry in enumerate(entries):
            within_bypass: bool = (
                context.var_args is not None
                and context.var_args.bypasses_parsing
                and i >= context.var_args_index
            )

            if entry == self.argument_separator and not within_bypass:
                context.no_keywords = True
                continue

            if not context.no_keywords and entry.startswith(self.keyword_prefix):
                self._next_keyword(context, parameters, within_bypass, entries, i)
                continue

            if (
                not context.no_keywords
                and self.char_keyword_prefix is not None
                and len(entry) > 1
                and entry.startswith(self.char_keyword_prefix)
            ):
                self._next_char_keywords(context, parameters, within_bypass, entries, i)
                continue

            if context.keyword_parameter is not None:
                self._next_keyword_value(context, entries, i)
                continue

            if context.var_kwarg is not None:
                self._next_var_kwarg_value(context, entries, i)
                continue

            if within_bypass:
                context.arguments.append(entry)
                continue
            elif (
                context.var_args is not None
                and len(context.arguments) > context.var_args_index
            ):
                context.arguments.append(
                    parse_argument_value_with_hooks(
                        context.var_args, entry, self.value_parsers
                    )
                )
                continue

            if len(context.arguments) >= len(parameters):
                raise ParsingError(
                    context.arguments[
                        len(parameters)
                        - (1 if len(context.arguments) == len(parameters) else 0)
                    ]
                    if context.arguments
                    else entry,
                    "Too many positional arguments",
                )

            parameter: CommandParameter = parameters[len(context.arguments)]
            if parameter.private_name in context.keyword_arguments:
                raise ParsingError(
                    entry,
                    f"Argument for {parameter.private_name} was supplied positionally and as keyword argument.",
                )

            if parameter.kind in (
                ParameterKind.KEYWORD_ONLY,
                ParameterKind.VAR_KEYWORD,
            ):
                raise ParsingError(
                    context.arguments[len(parameters)], "Too many positional arguments"
                )
            context.arguments.append(
                parse_argument_value_with_hooks(parameter, entry, self.value_parsers)
            )

        if context.keyword_parameter is not None:
            raise MissingKeywordArgumentValueError(
                context.keyword_parameter.name,
                f"'{context.keyword_parameter.name}' is missing a value",
            )
        if context.var_kwarg is not None:
            raise MissingKeywordArgumentValueError(
                context.var_kwarg, f"'{context.var_kwarg}' is missing a value"
            )

        self._validate(context, parameters)
        return context.arguments, context.keyword_arguments


def parse_parameters(
    parameters: Sequence[CommandParameter],
    entries: Sequence[str],
    keyword_prefix: str,
    argument_separator: str,
    parsers: ValueParsers,
    char_keyword_prefix: str
    | None = CommandParameterParser.DEFAULT_CHAR_KEYWORD_PREFIX,
) -> tuple[list[Any], dict[str, Any]]:
    """Parse parameters creating a temporary instance CommandParameterParser with the specified arguments."""

    return CommandParameterParser(
        keyword_prefix,
        argument_separator,
        parsers,
        char_keyword_prefix=char_keyword_prefix,
    ).parse(parameters, entries)


__all__ = [
    "CommandParameterParser",
    "ValueParser",
    "ValueParsers",
    "add_item_value_to_container_type_argument_value",
    "create_enum_parser",
    "create_literal_parser",
    "parse_argument_value_with_hooks",
    "parse_parameters",
]
