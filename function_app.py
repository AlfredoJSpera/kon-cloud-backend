import json
import logging
import os
from contextlib import closing
from uuid import UUID, uuid4

import azure.functions as func
import mssql_python


app = func.FunctionApp()

TODO_COLUMNS = "Id, title, url, completed"
UPDATE_COLUMNS = {
    "title": "title",
    "url": "url",
    "completed": "completed",
}


def _json_response(data, status_code=200, headers=None):
    return func.HttpResponse(
        json.dumps(data),
        status_code=status_code,
        mimetype="application/json",
        headers=headers,
    )


def _error_response(message, status_code):
    return _json_response({"error": message}, status_code)


def _get_connection_string():
    connection_string = os.environ.get("SqlConnectionString")
    if not connection_string:
        raise RuntimeError("SqlConnectionString is not configured")

    # Translate the existing Azure SQL binding string to mssql-python keywords.
    aliases = {
        "initial catalog": "Database",
        "user id": "UID",
        "password": "PWD",
    }
    unsupported = {
        "persist security info",
        "multipleactiveresultsets",
        "connection timeout",
    }
    parts = []
    for setting in connection_string.split(";"):
        if not setting.strip():
            continue

        key, separator, value = setting.partition("=")
        if not separator:
            raise RuntimeError("SqlConnectionString contains an invalid setting")

        normalized_key = " ".join(key.strip().lower().split())
        if normalized_key in unsupported or normalized_key == "driver":
            continue

        if normalized_key == "server" and value.strip().lower().startswith("tcp:"):
            value = value.strip()[4:]
        if normalized_key in {"encrypt", "trustservercertificate"}:
            value = {"true": "yes", "false": "no"}.get(
                value.strip().lower(), value.strip()
            )
        key = aliases.get(normalized_key, key.strip())
        parts.append(f"{key}={value.strip()}")

    return ";".join(parts)


def _open_connection():
    return mssql_python.connect(_get_connection_string(), timeout=30)


def _read_json_object(req):
    try:
        body = req.get_json()
    except ValueError:
        return None, "Request body must contain valid JSON"

    if not isinstance(body, dict):
        return None, "Request body must be a JSON object"
    return body, None


def _validate_todo_fields(body, *, partial):
    allowed_fields = set(UPDATE_COLUMNS)
    unknown_fields = set(body) - allowed_fields
    if unknown_fields:
        return None, f"Unknown field(s): {', '.join(sorted(unknown_fields))}"

    if not partial and "title" not in body:
        return None, "'title' is required"
    if partial and not body:
        return None, "At least one todo field is required"

    fields = {}
    for field, value in body.items():
        if field == "title":
            if not isinstance(value, str) or not value.strip():
                return None, "'title' must be a non-empty string"
            if len(value) > 200:
                return None, "'title' must be 200 characters or fewer"
            fields[field] = value.strip()
        elif field == "url":
            if not isinstance(value, str):
                return None, "'url' must be a string"
            if len(value) > 200:
                return None, "'url' must be 200 characters or fewer"
            fields[field] = value
        elif field == "completed":
            if not isinstance(value, bool):
                return None, "'completed' must be a boolean"
            fields[field] = value

    if not partial:
        fields.setdefault("url", "")
        fields.setdefault("completed", False)
    return fields, None


def _parse_todo_id(todo_id):
    try:
        return str(UUID(todo_id))
    except (ValueError, TypeError, AttributeError):
        return None


def _todo_from_row(row):
    return {
        "id": str(row[0]),
        "title": row[1],
        "url": row[2],
        "completed": bool(row[3]),
    }


def _database_error(operation):
    logging.exception("Todo database operation failed: %s", operation)
    return _error_response("An internal error occurred", 500)


@app.function_name(name="ListTodos")
@app.route(route="todos", methods=["GET"], auth_level=func.AuthLevel.FUNCTION)
def list_todos(req: func.HttpRequest) -> func.HttpResponse:
    try:
        with closing(_open_connection()) as connection:
            cursor = connection.cursor()
            cursor.execute(f"SELECT {TODO_COLUMNS} FROM dbo.ToDo ORDER BY Id")
            todos = [_todo_from_row(row) for row in cursor.fetchall()]
        return _json_response(todos)
    except Exception:
        return _database_error("list")


@app.function_name(name="CreateTodo")
@app.route(route="todos", methods=["POST"], auth_level=func.AuthLevel.FUNCTION)
def create_todo(req: func.HttpRequest) -> func.HttpResponse:
    body, error = _read_json_object(req)
    if error:
        return _error_response(error, 400)

    fields, error = _validate_todo_fields(body, partial=False)
    if error:
        return _error_response(error, 400)

    todo_id = str(uuid4())
    try:
        with closing(_open_connection()) as connection:
            cursor = connection.cursor()
            cursor.execute(
                "INSERT INTO dbo.ToDo (Id, title, url, completed) VALUES (?, ?, ?, ?)",
                todo_id,
                fields["title"],
                fields["url"],
                fields["completed"],
            )
            connection.commit()
        return _json_response(
            {"id": todo_id, **fields},
            status_code=201,
            headers={"Location": f"/api/todos/{todo_id}"},
        )
    except Exception:
        return _database_error("create")


@app.function_name(name="GetTodo")
@app.route(
    route="todos/{todo_id}", methods=["GET"], auth_level=func.AuthLevel.FUNCTION
)
def get_todo(req: func.HttpRequest) -> func.HttpResponse:
    todo_id = _parse_todo_id(req.route_params.get("todo_id"))
    if todo_id is None:
        return _error_response("'todo_id' must be a valid UUID", 400)

    try:
        with closing(_open_connection()) as connection:
            cursor = connection.cursor()
            cursor.execute(
                f"SELECT {TODO_COLUMNS} FROM dbo.ToDo WHERE Id = ?", todo_id
            )
            row = cursor.fetchone()
        if row is None:
            return _error_response("Todo not found", 404)
        return _json_response(_todo_from_row(row))
    except Exception:
        return _database_error("get")


@app.function_name(name="UpdateTodo")
@app.route(
    route="todos/{todo_id}", methods=["PATCH"], auth_level=func.AuthLevel.FUNCTION
)
def update_todo(req: func.HttpRequest) -> func.HttpResponse:
    todo_id = _parse_todo_id(req.route_params.get("todo_id"))
    if todo_id is None:
        return _error_response("'todo_id' must be a valid UUID", 400)

    body, error = _read_json_object(req)
    if error:
        return _error_response(error, 400)

    fields, error = _validate_todo_fields(body, partial=True)
    if error:
        return _error_response(error, 400)

    assignments = ", ".join(f"{UPDATE_COLUMNS[field]} = ?" for field in fields)
    values = [*fields.values(), todo_id]
    try:
        with closing(_open_connection()) as connection:
            cursor = connection.cursor()
            cursor.execute(
                f"UPDATE dbo.ToDo SET {assignments} WHERE Id = ?", *values
            )
            if cursor.rowcount == 0:
                return _error_response("Todo not found", 404)
            cursor.execute(
                f"SELECT {TODO_COLUMNS} FROM dbo.ToDo WHERE Id = ?", todo_id
            )
            row = cursor.fetchone()
            connection.commit()
        return _json_response(_todo_from_row(row))
    except Exception:
        return _database_error("update")


@app.function_name(name="DeleteTodo")
@app.route(
    route="todos/{todo_id}", methods=["DELETE"], auth_level=func.AuthLevel.FUNCTION
)
def delete_todo(req: func.HttpRequest) -> func.HttpResponse:
    todo_id = _parse_todo_id(req.route_params.get("todo_id"))
    if todo_id is None:
        return _error_response("'todo_id' must be a valid UUID", 400)

    try:
        with closing(_open_connection()) as connection:
            cursor = connection.cursor()
            cursor.execute("DELETE FROM dbo.ToDo WHERE Id = ?", todo_id)
            if cursor.rowcount == 0:
                return _error_response("Todo not found", 404)
            connection.commit()
        return func.HttpResponse(status_code=204)
    except Exception:
        return _database_error("delete")
