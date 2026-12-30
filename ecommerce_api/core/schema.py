"""How the OpenAPI description is generated, so that it shows what the API really sends."""

import re
from http import HTTPStatus

from django.utils.text import Truncator
from drf_spectacular.openapi import AutoSchema
from drf_spectacular.plumbing import ResolvedComponent
from drf_spectacular.utils import inline_serializer
from rest_framework import serializers
from rest_framework.permissions import AllowAny, IsAdminUser

ERROR = ResolvedComponent(
    name='Error',
    type=ResolvedComponent.SCHEMA,
    object='Error',
    schema={
        'type': 'object',
        'description': 'Every error has this format.',
        'properties': {
            'success': {'type': 'boolean', 'enum': [False]},
            'message': {'type': 'string', 'example': 'Validation failed'},
            'errors': {
                'description': 'Details, if there are any. For wrong input: the messages by field.',
                'example': {'name': ['This field is required.']},
            },
        },
        'required': ['success', 'message'],
    },
)

PAGINATION = ResolvedComponent(
    name='Pagination',
    type=ResolvedComponent.SCHEMA,
    object='Pagination',
    schema={
        'type': 'object',
        'properties': {
            'next': {'type': 'string', 'format': 'uri', 'nullable': True, 'description': 'Address of the next page.'},
            'previous': {'type': 'string', 'format': 'uri', 'nullable': True},
            'count': {'type': 'integer', 'description': 'Number of results on all pages.', 'example': 57},
            'current_page': {'type': 'integer', 'example': 1},
            'total_pages': {'type': 'integer', 'example': 6},
            'page_size': {'type': 'integer', 'example': 10},
        },
        'required': ['next', 'previous', 'count', 'current_page', 'total_pages', 'page_size'],
    },
)


def message_response(name, data=None, **fields):
    """
    A serializer for the views that put a message into `data`: `{"message": "...", "data": {...}}`.

    `data` is the serializer of the inner data, or `None` if that is always empty.
    """
    fields = {'message': serializers.CharField(), **fields}
    if data is not None:
        fields['data'] = data
    return inline_serializer(name, fields)


class ApiSchema(AutoSchema):
    """
    Describes the format that `ApiResponseRenderer` gives to every response, and the errors that every
    view can return. A summary is taken from the first sentence of the description.
    """

    def get_summary(self):
        summary = super().get_summary()
        if summary is None:
            first = re.split(r'(?<=[.!?])\s', self.get_description() or '', maxsplit=1)[0]
            summary = Truncator(first.replace('\n', ' ').rstrip('.')).chars(100) or None
        return summary

    def _get_response_bodies(self, direction='response'):
        responses = super()._get_response_bodies(direction)
        if self.view.__class__.__name__ == 'SpectacularAPIView' or direction != 'response':
            return responses
        for code in self.get_possible_errors() - responses.keys():
            responses[code] = {'description': f'{HTTPStatus(int(code)).phrase}.'}
        for code, response in responses.items():
            if code >= '400':
                content = {'schema': self.register(ERROR)}
                if code != '400':  # The schema has an example of wrong input.
                    content['example'] = {'success': False, 'message': str(response['description'])}
                response['content'] = {'application/json': content}
            elif code not in ('204', '205'):
                self.wrap(response)
        return dict(sorted(responses.items()))

    def get_possible_errors(self):
        codes = set()
        if self.view.get_throttles():
            codes.add('429')
        if self.method in ('POST', 'PUT', 'PATCH') and self.get_request_serializer():
            codes.add('400')
        if '{' in self.path:
            codes.add('404')
        permissions = [permission for permission in self.view.get_permissions() if not isinstance(permission, AllowAny)]
        if permissions and {} not in (self.get_auth() or [{}]):
            codes.add('401')
        if any(isinstance(permission, IsAdminUser) for permission in permissions):
            codes.add('403')
        return codes

    def register(self, component):
        self.registry.register_on_missing(component)
        return component.ref

    def wrap(self, response):
        """Put the schema of the data into the format of `ApiResponse.success()`."""
        content = response.get('content', {}).get('application/json', {})
        data = content.get('schema')
        meta = None
        if data and data.get('$ref', '').startswith('#/components/schemas/Paginated'):
            name = data['$ref'].rsplit('/', 1)[1]
            meta = {
                'type': 'object',
                'properties': {'pagination': self.register(PAGINATION)},
                'required': ['pagination'],
            }
            data = self.registry[name, ResolvedComponent.SCHEMA].schema
        properties = {
            'success': {'type': 'boolean', 'enum': [True]},
            'message': {'type': 'string', 'example': 'Success'},
            'data': data if data is not None else {'nullable': True, 'description': 'Always null.', 'enum': [None]},
        }
        if meta:
            properties['meta'] = meta
        response['content'] = {
            'application/json': {
                **content,
                'schema': {'type': 'object', 'properties': properties, 'required': list(properties)},
            }
        }


def remove_paginated_components(result, generator, request, public):
    """The pages of a list are described where they are used, see `ApiSchema.wrap()`."""
    schemas = result.get('components', {}).get('schemas', {})
    for name in [name for name in schemas if name.startswith('Paginated')]:
        del schemas[name]
    return result
