"""Keep reliability metadata consistent across the documented API operations."""

from test_openapi_contract import METHODS, resolve, validate_value
# Explicit re-export keeps the shared fixture visible to pytest discovery.
from test_openapi_contract import specification as specification


def operations(specification):
    for item in specification['paths'].values():
        for method, operation in item.items():
            if method in METHODS:
                yield operation


def test_every_documented_response_requires_a_server_request_identifier(specification):
    for operation in operations(specification):
        for value in operation['responses'].values():
            response = resolve(specification, value)
            header = resolve(specification, response['headers']['X-Request-ID'])
            assert header['required'] is True
            assert header['schema']['type'] == 'string'
            assert header['schema']['format'] == 'uuid'
            validate_value(specification, header['schema'], '12345678-1234-4123-8123-123456789abc')


def test_internal_and_busy_errors_keep_existing_unavailable_variants(specification):
    internal = {'error': {'code': 'internal_error', 'message': 'An internal error occurred.'}}
    busy = {'error': {'code': 'database_unavailable',
                      'message': 'Database temporarily unavailable. Please try again.'}}
    for operation in operations(specification):
        response = resolve(specification, operation['responses']['500'])
        assert set(response['content']) == {'application/json'}
        media = response['content']['application/json']
        assert media['example'] == internal
        validate_value(specification, media['schema'], internal)
        if operation.get('x-required-permissions'):
            unavailable = resolve(specification, operation['responses']['503'])
            media = unavailable['content']['application/json']
            examples = {name: resolve(specification, value)['value']
                        for name, value in media['examples'].items()}
            assert examples['database_unavailable'] == busy
            assert examples['auth_unavailable']['error']['code'] == 'auth_unavailable'
            validate_value(specification, media['schema'], busy)
    ai = specification['paths']['/api/ai/suggestions']['post']['responses']['503']
    examples = resolve(specification, ai)['content']['application/json']['examples']
    assert examples['ai_unavailable']['value']['error']['code'] == 'ai_unavailable'
