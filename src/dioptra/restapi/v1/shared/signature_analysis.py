# This Software (Dioptra) is being made available as a public service by the
# National Institute of Standards and Technology (NIST), an Agency of the United
# States Department of Commerce. This software was developed in part by employees of
# NIST and in part by NIST contractors. Copyright in portions of this software that
# were developed by NIST contractors has been licensed or assigned to NIST. Pursuant
# to Title 17 United States Code Section 105, works of NIST employees are not
# subject to copyright protection in the United States. However, NIST may hold
# international copyright in software created by its employees and domestic
# copyright (or licensing rights) in portions of software that were assigned or
# licensed to NIST. To the extent that NIST holds copyright in this software, it is
# being made available under the Creative Commons Attribution 4.0 International
# license (CC BY 4.0). The disclaimers of the CC BY 4.0 license apply to all parts
# of the software developed or licensed by NIST.
#
# ACCESS THE FULL CC BY 4.0 LICENSE HERE:
# https://creativecommons.org/licenses/by/4.0/legalcode
"""
Extract task plugin function signature information from Python source code.
"""

import ast as ast_module  # how many variables named "ast" might we have...
import itertools
import re
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any, Container, Iterator, Optional, Union

from dioptra.restapi.errors import InvalidPythonError
from dioptra.task_engine import type_registry

_PYTHON_TO_DIOPTRA_TYPE_NAME = {
    "str": "string",
    "int": "integer",
    "float": "number",
    "bool": "boolean",
    "None": "null",
}


def _is_constant(ast: ast_module.AST, value: Any) -> bool:
    """
    Determine whether the given AST node represents a constant (literal) of
    the given value.

    Args:
        ast: An AST node
        value: A value to compare to

    Returns:
        True if the AST node is a constant of the given value; False if not
    """
    return isinstance(ast, ast_module.Constant) and ast.value == value


def _is_simple_dotted_name(node: ast_module.AST) -> bool:
    """
    Determine whether the given AST node represents a simple name or dotted
    name, like "foo", "foo.bar", "foo.bar.baz", etc.

    Args:
        node: The AST node

    Returns:
        True if the node represents a simple dotted name; False if not
    """
    return isinstance(node, ast_module.Name) or (
        isinstance(node, ast_module.Attribute) and _is_simple_dotted_name(node.value)
    )


def _update_symbols(symbol_tree: dict[str, Any], name: str) -> dict[str, Any]:
    """
    Update/modify the given symbol tree such that it includes the given
    name.

    The symbol tree is conceptually roughly a symbol hierarchy.  This is how
    modules and other types of values are naturally arranged in Python.  An
    import statement (assuming it is correct, and in the absence of any way or
    desire to check, we assume they are all correct) reflects this hierarchy,
    and the hierarchy may be inferred from it.

    It is implemented as a nested dict of dicts.  The dicts map a symbol name
    to other dicts which may have other symbol names, which map to other dicts,
    etc.  One can look up a symbol to get a "value", but we don't actually have
    access to any runtime values.  A symbol's "value" in this tree will be
    whatever dict it maps to (which may be empty).

    Importantly, aliasing present in import statements ("as" clauses) is
    reflected in the symbol tree by referring to the same dict in multiple
    places.  This means the structure is not technically a tree, since nodes
    can have in-degree greater than one.  But it makes aliasing trivial to
    deal with: you can use the "is" operator to check whether two symbols'
    "values" are the same.

    Args:
        symbol_tree: A symbol tree structure to update
        name: The name to update the tree with

    Returns:
        The resulting "value" of the symbol after the tree has been updated
    """
    names = name.split(".")

    curr_mod = symbol_tree
    for symbol_name in names:
        curr_mod = curr_mod.setdefault(symbol_name, {})

    return curr_mod


def _look_up_symbol(
    symbol_tree: Optional[dict[str, Any]], name: str
) -> Optional[dict[str, Any]]:
    """
    Look up a symbol in the given symbol tree and return its "value".  The
    symbol tree data structure is comprised of nested dicts, so the value
    returned (if the symbol is found) is always a dict.

    Args:
        symbol_tree: A symbol tree structure
        name: The name to look up, as a string.  E.g. "foo", "foo.bar", etc.

    Returns:
        The value of the given symbol, or None if it was not found in the
            symbol tree
    """
    if not name:
        # Just in case...
        raise ValueError("Symbol name must not be null/empty")

    if not symbol_tree:
        result = None
    else:
        dot_idx = name.find(".")
        if dot_idx == -1:
            result = symbol_tree.get(name)
        else:
            result = _look_up_symbol(
                symbol_tree.get(name[:dot_idx]), name[dot_idx + 1 :]
            )

    return result


def _are_aliases(symbol_tree: dict[str, Any], name1: str, name2: str) -> bool:
    """
    Determine whether two symbol names refer to the same value.

    Args:
        symbol_tree: A symbol tree structure
        name1: A symbol name
        name2: A symbol name

    Returns:
        True if both symbol names are defined and resolve to the same value;
        False if not
    """
    name1_value = _look_up_symbol(symbol_tree, name1)
    name2_value = _look_up_symbol(symbol_tree, name2)

    return (
        name1_value is not None
        and name2_value is not None
        and name1_value is name2_value
    )


def _process_import(stmt: ast_module.AST, symbol_tree: dict[str, Any]) -> None:
    """
    Update the given symbol tree according to the given import statement.  This
    can add new symbols to the tree, or change what existing symbols refer to.

    Args:
        stmt: A stmt AST node.  Node types other than Import and ImportFrom
            are ignored.
        symbol_tree: A symbol tree structure to update.
    """
    if isinstance(stmt, ast_module.Import):
        # For a normal import, update the hierarchy according to the
        # imported name.  If aliased, also introduce an alias symbol at
        # the top level.
        for alias in stmt.names:
            value = _update_symbols(symbol_tree, alias.name)

            if alias.asname:
                symbol_tree[alias.asname] = value

    elif isinstance(stmt, ast_module.ImportFrom):
        # for mypy: how can a "from <module> import ...", import from nothing?
        # But module is apparently optional...
        assert stmt.module

        # Can't hope to interpret relative imports by themselves, because
        # we don't know what they're relative to.  So just ignore those.
        # E.g. "from ...foo import bar".
        if stmt.level == 0:
            # Update the symbol hierarchy with the module name
            # (from "...").  This identifies a module to import from.
            mod_value = _update_symbols(symbol_tree, stmt.module)

            # Each imported symbol is introduced at the sub-module level
            # (from ... import "..."), since the statement implies that
            # symbol exists there.  If the symbol is not aliased, it is
            # also introduced at the top level.  If it is aliased, only the
            # alias is introduced at the top level.
            for alias in stmt.names:
                value = mod_value.setdefault(alias.name, {})
                if alias.asname:
                    symbol_tree[alias.asname] = value
                else:
                    symbol_tree[alias.name] = value


def _is_register_decorator(decorator_symbol: str, symbol_tree: dict[str, Any]) -> bool:
    """
    Try to detect a pyplugs registration decorator symbol.  In dioptra, the
    "register" symbol is defined in the "dioptra.pyplugs" module.  So one could
    import the dioptra.pyplugs module and just access the "register" symbol
    from there, or import the "register" symbol directly.  E.g.

        import dioptra.pyplugs

        @dioptra.pyplugs.register
        def foo():
            pass

    Or:

        from dioptra import pyplugs

        @pyplugs.register
        def foo():
            pass

    Or:

        from dioptra.pyplugs import register

        @register
        def foo():
            pass

    In the first two cases, our symbol tree would contain "dioptra.pyplugs"
    but not "register" since the latter was never mentioned in an import
    statement.  In the last case, the whole "dioptra.pyplugs.register" symbol
    would be present.  We need to handle both cases.  This should also be
    transparent to aliasing, e.g.

        from dioptra import pyplugs as bar

        @bar.register
        def foo():
            pass

    must also work.

    Args:
        decorator_symbol: A decorator symbol used on a function, as a string,
            e.g. "foo", "foo.bar", etc
        symbol_tree: A data structure representing symbol hierarchy inferred
            from import statements

    Returns:
        True if the decorator symbol represents a task plugin registration
        decorator; False if not
    """

    if _are_aliases(symbol_tree, "dioptra.pyplugs.register", decorator_symbol):
        result = True

    elif decorator_symbol.endswith(".register"):
        deco_prefix = decorator_symbol[:-9]
        result = _are_aliases(symbol_tree, "dioptra.pyplugs", deco_prefix)

    else:
        result = False

    return result


def _is_task_plugin(
    func_def: ast_module.FunctionDef, symbol_tree: dict[str, Any]
) -> bool:
    """
    Determine whether the given function definition is defining a task plugin.

    Args:
        func_def: A function definition AST node
        symbol_tree: A data structure representing symbol hierarchy inferred
            from import statements

    Returns:
        True if the function definition is for a task plugin; False if not
    """
    for decorator_expr in func_def.decorator_list:
        # we will only handle simple decorator expressions: simple dotted
        # names, optionally with a function call.
        if _is_simple_dotted_name(decorator_expr):
            decorator_symbol = ast_module.unparse(decorator_expr)

        elif isinstance(decorator_expr, ast_module.Call) and _is_simple_dotted_name(
            decorator_expr.func
        ):
            decorator_symbol = ast_module.unparse(decorator_expr.func)

        else:
            decorator_symbol = None

        if decorator_symbol and _is_register_decorator(decorator_symbol, symbol_tree):
            result = True
            break
    else:
        result = False

    return result


def _find_plugins(
    ast: ast_module.Module,
) -> Iterator[tuple[ast_module.FunctionDef, dict[str, Any]]]:
    """
    Find AST nodes corresponding to task plugin functions.

    Args:
        ast: An AST node.  Plugin functions will only be found inside Module
            nodes

    Yields:
        Task plugin function nodes and a snapshot of their import context.
    """
    if isinstance(ast, ast_module.Module):
        symbol_tree: dict[str, Any] = {}
        for stmt in ast.body:
            if isinstance(stmt, (ast_module.Import, ast_module.ImportFrom)):
                _process_import(stmt, symbol_tree)

            elif isinstance(stmt, ast_module.FunctionDef) and _is_task_plugin(
                stmt, symbol_tree
            ):
                yield stmt, deepcopy(symbol_tree)

def _derive_type_name_from_annotation(annotation_ast: ast_module.AST) -> Optional[str]:
    """
    Try to derive a suitable Dioptra type name from a type annotation AST.
    Annotations can be arbitrarily complex and even nonsensical (not all
    kind of errors are caught at parse time), so derivation may fail depending
    on the AST.

    Args:
        annotation_ast: An AST used as an argument or return type annotation

    Returns:
        A type name if one could be derived, or None if one could not be
        derived from the given annotation
    """

    # "None" isn't a type, but is used to mean the type of None
    if _is_constant(annotation_ast, None):
        type_name_suggestion = "null"

    # A name, e.g. int
    elif isinstance(annotation_ast, ast_module.Name):
        type_name_suggestion = annotation_ast.id

    # A string literal, e.g. "foo".  Can be used in Python code to defer
    # evaluation of an annotation.
    elif isinstance(annotation_ast, ast_module.Constant) and isinstance(
        annotation_ast.value, str
    ):
        type_name_suggestion = annotation_ast.value

    # Frequently used annotation expressions, e.g. list[str] is a "Subscript",
    # and str | int is a "BinOp".
    elif isinstance(
        annotation_ast, (ast_module.Subscript, ast_module.BinOp)
    ) or _is_simple_dotted_name(annotation_ast):
        type_name_suggestion = ast_module.unparse(annotation_ast)

    else:
        type_name_suggestion = None

    # normalize the suggestion, if we were able to derive one
    if type_name_suggestion:
        type_name_suggestion = type_name_suggestion.strip()
        type_name_suggestion = type_name_suggestion.lower()
        type_name_suggestion = type_name_suggestion.replace(" ", "")
        # Replace non-alphanumerics with underscores
        type_name_suggestion = re.sub(r"\W+", "_", type_name_suggestion)
        # Condense multiple underscores to one
        type_name_suggestion = re.sub("_+", "_", type_name_suggestion)
        type_name_suggestion = type_name_suggestion.strip("_")

        # Try to map to a Dioptra builtin type name.
        type_name_suggestion = _PYTHON_TO_DIOPTRA_TYPE_NAME.get(
            type_name_suggestion, type_name_suggestion
        )

        # After all this, if we wound up with an empty string, we failed.
        # If the name doesn't begin with a letter (like all good identifiers
        # should), we also failed.
        if not type_name_suggestion or not type_name_suggestion[0].isalpha():
            type_name_suggestion = None

    return type_name_suggestion


def _make_unique_type_name(existing_types: Container[str]) -> str:
    """
    Make a unique type name, i.e. one which doesn't exist in existing_types.
    One never knows if a user's type annotation actually resulted in a derived
    type name which matches our chosen unique name syntax.  So it is not
    sufficient to maintain a counter elsewhere which is incremented every time
    we need a new unique name.  That might result in name collisions.  So this
    is done conservatively (if inefficiently) by concatenating a base name with
    an incrementing integer counter starting at 1, until we obtain a name which
    has not previously been seen.

    :param existing_types: A container of existing type names
    :return: A new type name which is not in the container
    """
    counter = 1
    type_name = f"type{counter}"
    while type_name in existing_types:
        counter += 1
        type_name = f"type{counter}"

    return type_name


def _pos_args_defaults(
    args: ast_module.arguments,
) -> Iterator[tuple[ast_module.arg, Optional[ast_module.expr]]]:
    """
    Generate the positional argument AST nodes paired with their defined
    default AST nodes (if any), contained within the given AST arguments value.
    This requires a bit of coding since pos args/defaults aren't stored in a
    way you can straightforwardly just zip them up.  This includes all
    positional-only and "regular" (non-keyword-only) arguments, in the order
    they appear in the function signature.

    Args:
        args: An AST arguments value

    Yields:
        positional arg, arg default pairs.  If an arg does not have a default
            defined in the signature, it is generated as None.
    """
    num_pos_args = len(args.posonlyargs) + len(args.args)
    idx_first_defaulted_arg = num_pos_args - len(args.defaults)

    for arg_idx, arg in enumerate(itertools.chain(args.posonlyargs, args.args)):
        if arg_idx >= idx_first_defaulted_arg:
            arg_default = args.defaults[arg_idx - idx_first_defaulted_arg]
        else:
            arg_default = None

        yield arg, arg_default


def _func_args_defaults(
    func: ast_module.FunctionDef,
) -> Iterator[tuple[ast_module.arg, Optional[ast_module.expr]]]:
    """
    Generate all argument AST nodes paired with their defined default AST nodes
    (if any).  This includes positional-only and keyword-only arguments, in the
    order they appear in the function signature.

    Args:
        func: A FunctionDef AST node representing a function definition

    Yields:
        arg, arg default pairs.  If an arg does not have a default defined in
            the signature, it is generated as None.
    """
    yield from _pos_args_defaults(func.args)
    yield from zip(func.args.kwonlyargs, func.args.kw_defaults)


def _resolve_typing_name(name: str, symbol_tree: dict[str, Any]) -> str:
    """Resolve typing module/member aliases."""
    module_name, separator, member_name = name.rpartition(".")
    if separator and _are_aliases(symbol_tree, module_name, "typing"):
        return f"typing.{member_name}"

    typing_symbols = _look_up_symbol(symbol_tree, "typing")
    if typing_symbols is not None:
        for member_name in typing_symbols:
            qualified_name = f"typing.{member_name}"
            if _are_aliases(symbol_tree, name, qualified_name):
                return qualified_name

    return name


def _build_union_definition(
    members: list[str | dict[str, Any]],
) -> dict[str, Any]:
    """Combine derived types into a union, flattening union members."""
    flattened: list[str | dict[str, Any]] = []
    for member in members:
        if isinstance(member, dict) and "union" in member:
            flattened.extend(member["union"])
        else:
            flattened.append(member)
    return {"union": flattened}

def _union_members(
    definition: str | dict[str, Any],
) -> list[Any] | None:
    """
    Returns a flattened list containing the union members. Returns None if
    union value is empty or not a list.

    Example:
        >>> _union_members({"union": ["integer", {"union": ["string", "null"]}]})
        ['integer', 'string', 'null']
    """
    if isinstance(definition, dict) and set(definition) == {"union"}:
        members = definition["union"]
        if not isinstance(members, list) or not members:
            return None

        flattened = []
        for member in members:
            nested_members = _union_members(member)
            if nested_members is None:
                return None
            flattened.extend(nested_members)
        return flattened
    return [definition]


def _type_definitions_match(
    inferred: str | dict[str, Any] | None,
    existing: str | dict[str, Any] | None,
) -> bool:
    """Compare type definitions recursively.

    Args:
        inferred: The type definition inferred from an annotation.
        existing: The existing type definition to compare against.

    Returns:
        True if the definitions match; False if either is None or they differ.
    """
    if inferred is None or existing is None:
        return False

    if isinstance(inferred, str):
        return inferred == existing
    if isinstance(existing, str):
        return False

    if (
        isinstance(inferred, dict) and set(inferred) == {"union"}
    ) or (
        isinstance(existing, dict) and set(existing) == {"union"}
    ):
        inferred_members = _union_members(inferred)
        existing_members = _union_members(existing)
        if inferred_members is None or existing_members is None:
            return False
        all_inferred_members_match = all(
            any(_type_definitions_match(member, other) for other in existing_members)
            for member in inferred_members
        )
        all_existing_members_match = all(
            any(_type_definitions_match(member, other) for other in inferred_members)
            for member in existing_members
        )
        return all_inferred_members_match and all_existing_members_match

    if len(inferred) != 1 or inferred.keys() != existing.keys():
        return False

    kind = next(iter(inferred)) # get the only key in the dictionary
    inferred_value = inferred[kind]
    existing_value = existing[kind]

    match kind:
        case "list":
            # {"list": "integer"}
            return _type_definitions_match(inferred_value, existing_value)

        case "tuple":
            # {"tuple": ["integer", "string"]}

            if not isinstance(inferred_value, list) or not isinstance(existing_value, list):
                return False

            if len(inferred_value) != len(existing_value):
                return False

            return all(
                _type_definitions_match(inferred_item, existing_item)
                for inferred_item, existing_item in zip(inferred_value, existing_value)
            )

        case "mapping":
            # {"mapping": {"name": "string", "age": "integer"}}
            if isinstance(inferred_value, dict) and isinstance(existing_value, dict):
                if inferred_value.keys() != existing_value.keys():
                    return False
                if not all(isinstance(key, str) for key in inferred_value):
                    return False
                return all(
                    _type_definitions_match(value, existing_value[key])
                    for key, value in inferred_value.items()
                )

            # {"mapping": ["string", "integer"]}
            if not isinstance(inferred_value, list) or not isinstance(
                existing_value, list
            ):
                return False
            if len(inferred_value) != 2 or len(existing_value) != 2:
                return False
            inferred_key, inferred_item = inferred_value
            existing_key, existing_item = existing_value
            if (
                inferred_key not in ("string", "integer")
                or inferred_key != existing_key
            ):
                return False
            return _type_definitions_match(inferred_item, existing_item)

    return False

def _derive_type_definition_from_annotation(
    annotation_ast: ast_module.AST,
    symbol_tree: dict[str, Any] | None = None,
) -> str | dict[str, Any] | None:
    """Derive a type definition from an annotation.

    Args:
        annotation_ast: The AST node for the type annotation.
        symbol_tree: The import context used to resolve typing aliases.

    Returns:
        A string for a simple type or a dictionary for a composite type.
        None if the annotation or any nested member is unsupported.
    """
    if symbol_tree is None:
        symbol_tree = {}

    match annotation_ast:
        case ast_module.Name() | ast_module.Attribute():
            # int, Model, np.ndarray, typing.Any.
            if not _is_simple_dotted_name(annotation_ast):
                return None
            name = _resolve_typing_name(
                ast_module.unparse(annotation_ast), symbol_tree
            )
            if name == "typing.Any":
                return "any"
            return _derive_type_name_from_annotation(annotation_ast)

        case ast_module.Constant(value=None):
            # None
            return "null"

        case ast_module.Constant(value=str() as annotation):
            # "Model", "list[str]"
            try:
                parsed = ast_module.parse(annotation, mode="eval").body
            except SyntaxError:
                return None
            return _derive_type_definition_from_annotation(parsed, symbol_tree)

        case ast_module.Subscript():
            # list[str], dict[int, str]
            return _derive_subscript_definition(annotation_ast, symbol_tree)

        case ast_module.BinOp(op=ast_module.BitOr()):
            # int | str
            left = _derive_type_definition_from_annotation(
                annotation_ast.left, symbol_tree
            )
            right = _derive_type_definition_from_annotation(
                annotation_ast.right, symbol_tree
            )
            if left is None or right is None:
                return None
            return _build_union_definition([left, right])

        case _:
            return None


def _derive_subscript_definition(
    annotation: ast_module.Subscript,
    symbol_tree: dict[str, Any],
) -> dict[str, Any] | None:
    """Derive a definition for list[T], dict[K, V], and other supported containers."""
    if not _is_simple_dotted_name(annotation.value):
        return None

    container = _resolve_typing_name(ast_module.unparse(annotation.value), symbol_tree)
    arguments = annotation.slice

    match container:
        case "list" | "typing.List":
            # list[str], List[str]
            item_type = _derive_type_definition_from_annotation(arguments, symbol_tree)
            if item_type is None:
                return None
            return {"list": item_type}

        case "dict" | "typing.Dict":
            # dict[str, int], Dict[str, int]
            if not isinstance(arguments, ast_module.Tuple) or len(arguments.elts) != 2:
                return None
            key_annotation, value_annotation = arguments.elts
            key_type = _derive_type_definition_from_annotation(
                key_annotation, symbol_tree
            )
            value_type = _derive_type_definition_from_annotation(
                value_annotation, symbol_tree
            )
            if key_type not in ("string", "integer") or value_type is None:
                return None
            return {"mapping": [key_type, value_type]}

        case "typing.Optional":
            # Optional[int]
            item_type = _derive_type_definition_from_annotation(arguments, symbol_tree)
            if item_type is None:
                return None
            return _build_union_definition([item_type, "null"])

        case "tuple" | "typing.Tuple" | "typing.Union":
            # tuple[int], Tuple[int, str, int], Union[int, None]
            elements = (
                arguments.elts if isinstance(arguments, ast_module.Tuple) else [arguments]
            )
            member_types: list[str | dict[str, Any]] = []
            for element in elements:
                member_type = _derive_type_definition_from_annotation(
                    element, symbol_tree
                )
                if member_type is None:
                    return None
                member_types.append(member_type)

            if container == "typing.Union":
                return _build_union_definition(member_types) if member_types else None
            
            return {"tuple": member_types}

        case _:
            return None


def _derive_type_suggestion(
    annotation: ast_module.expr | None,
    symbol_tree: dict[str, Any],
) -> dict[str, Any]:
    """Derive a suggestion from an annotation."""

    name = _derive_type_name_from_annotation(annotation) if annotation else None

    definition = _derive_type_definition_from_annotation(annotation, symbol_tree) if annotation else None
    
    if isinstance(definition, str) and definition in type_registry.BUILTIN_TYPES:
        name = definition

    return {
        "suggestion": name,
        "type_annotation": ast_module.unparse(annotation) if annotation else None,
        "type_definition": definition,
    }


def _get_function_signature(
    func: ast_module.FunctionDef,
    symbol_tree: dict[str, Any],
) -> dict[str, Any]:
    """Build inputs and outputs with a separate type suggestion for each parameter."""
    
    parameters: list[tuple[dict[str, Any], ast_module.expr | None]] = [
        (
            {"name": arg.arg, "type": None, "required": default is None},
            arg.annotation,
        )
        for arg, default in _func_args_defaults(func)
    ]

    inputs = [parameter for parameter, _ in parameters]
    outputs: list[dict[str, Any]] = []

    if func.returns is not None and not _is_constant(func.returns, None):
        output: dict[str, Any] = {"name": "output", "type": None}
        outputs.append(output)
        parameters.append((output, func.returns))

    used_names: set[str] = set()
    unnamed_parameters: list[tuple[dict[str, Any], dict[str, Any]]] = []

    # first pass to reserve all annotation-derived names 
    for parameter, annotation in parameters:
        suggestion = _derive_type_suggestion(annotation, symbol_tree)
        name = suggestion["suggestion"]
        parameter["type"] = name
        parameter["suggestion"] = suggestion
        if name:
            used_names.add(name)
        else:
            unnamed_parameters.append((parameter, suggestion))

    generated_names: dict[str, str] = {}
    for parameter, suggestion in unnamed_parameters:
        annotation_text = suggestion.get("type_annotation")
        name = generated_names.get(annotation_text) if annotation_text else None
        if name is None:
            name = _make_unique_type_name(used_names)
            if annotation_text:
                # record the name for reuse with identical annotations
                generated_names[annotation_text] = name
            used_names.add(name)

        parameter["type"] = name
        suggestion["suggestion"] = name

    return {
        "name": func.name,
        "inputs": inputs,
        "outputs": outputs,
    }


def get_plugin_signatures(
    python_source: str, filepath: Optional[Union[str, Path]] = None
) -> Iterator[dict[str, Any]]:
    """
    Extract plugin signatures and build signature information structures from
    all task plugins defined in the given source code.

    Args:
        python_source: Some Python source code; should be complete with
            supporting import statements to assist in understanding what
            symbols mean
        filepath: A value representative of where the python source came from.
            This is an optional arg passed on to the underlying compile()
            function, which documents it as:  "The filename argument should
            give the file from which the code was read; pass some recognizable
            value if it wasn't read from a file ('<string>' is commonly used)."

    Yields:
        Function signature information data structures, as dicts

    Raises:
        InvalidPythonError: If the python code cannot be parsed
    """
    try:
        if filepath:
            ast = ast_module.parse(
                python_source, filename=filepath, feature_version=sys.version_info[0:2]
            )
        else:
            ast = ast_module.parse(python_source, feature_version=sys.version_info[0:2])
    except SyntaxError as e:
        raise InvalidPythonError(f"Failed to parse Python source: {e}") from e

    for plugin_func, symbol_tree in _find_plugins(ast):
        yield _get_function_signature(plugin_func, symbol_tree)


def get_plugin_signatures_from_file(
    filepath: Union[str, Path], encoding: str = "utf-8"
) -> Iterator[dict[str, Any]]:
    """
    Extract plugin signatures and build signature information structures from
    all task plugins defined in the given Python source file.

    Args:
        filepath: A path to a file with Python source code; should be complete
            with supporting import statements to assist in understanding what
            symbols mean
        encoding: A text encoding used to read the given source file

    Returns:
        An iterator of function signature information data structures, as dicts
    """
    filepath = Path(filepath)
    python_source = filepath.read_text(encoding=encoding)

    return get_plugin_signatures(python_source, filepath)
