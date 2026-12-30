"""
`conftest.py` compares every response in the tests with the description of the API. The tests here send the
requests that no other test sends, and check that the comparison finds mistakes.
"""

import re
from types import SimpleNamespace

from django.core import mail
from django.urls import reverse
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken

from account.models import UserAccount
from coupons.models import Coupon
from orders.models import Order, OrderItem
from orders.tests.test_orders import create_shop
from shop.models import ProductVariant, Review

from .contract import check_response, get_description


class DescribedResponsesTest(APITestCase):
    def setUp(self):
        create_shop(self)
        self.client.force_authenticate(self.user)

    def send(self, method, url, data=None, status=200):
        response = getattr(self.client, method)(url, data, format='json')
        self.assertEqual(response.status_code, status, response.data)
        return response

    def test_addresses(self):
        url = reverse('api-v1:address-detail', args=[self.address.pk])
        address = self.send('get', url).json()['data']
        self.send('put', url, address)
        self.send('patch', url, {'city': 'Gaza'})
        self.send('delete', url, status=204)

    def test_coupons(self):
        self.client.force_authenticate(self.staff)
        data = {'code': 'TEN', 'valid_from': '2026-01-01T00:00Z', 'valid_to': '2036-01-01T00:00Z', 'discount': 10}
        self.send('post', reverse('api-v1:coupon-list'), data, status=201)
        self.send('get', reverse('api-v1:coupon-list'))
        url = reverse('api-v1:coupon-detail', args=[Coupon.objects.get().pk])
        self.send('get', url)
        self.send('put', url, data)
        self.send('delete', url)

    def test_orders(self):
        order = Order.objects.create(user=self.user, address=self.address)
        OrderItem.objects.create(order=order, product=self.product)
        self.send('get', reverse('api-v1:order-list'))
        self.client.force_authenticate(self.staff)
        self.send('put', reverse('api-v1:order-detail', args=[order.pk]), {'shipping_cost': '5.00'})

    def test_products(self):
        url = reverse('api-v1:product-user-products')
        self.send('get', f'{url}?username=seller')
        self.client.force_authenticate(self.seller)
        self.send('get', url)
        data = {'name': 'Lamp', 'description': 'New', 'price': '5.00', 'stock': 3, 'category': self.category.slug}
        self.send('put', reverse('api-v1:product-detail', args=[self.product.slug]), data)
        variant = ProductVariant.objects.create(product=self.product, options={'Color': 'Red'}, price=5)
        url = reverse('api-v1:product-variants-detail', args=[self.product.slug, variant.pk])
        self.send('put', url, self.send('get', url).json()['data'])

    def test_reviews(self):
        order = Order.objects.create(user=self.user, status=Order.Status.PAID)
        OrderItem.objects.create(order=order, product=self.product)
        review = Review.objects.create(product=self.product, user=self.user, rating=5)
        url = reverse('api-v1:product-reviews-detail', args=[self.product.slug, review.pk])
        self.send('get', url)
        self.send('put', url, {'rating': 4})

    def test_accounts(self):
        self.send('get', reverse('auth:staff_check'))
        self.send('post', reverse('auth:jwt-verify'), {'token': str(AccessToken.for_user(self.user))})
        new = 'An0ther-Pass'
        data = {'current_password': 'password', 'new_password': new, 're_new_password': new}
        self.send('post', '/auth/set-password/', data, status=204)

        self.client.force_authenticate(None)
        self.send('post', '/auth/reset-password/', {'email': self.user.email}, status=204)
        uid, token = re.search(r'([\w-]+)/([\w]+-[\w]+)\s', mail.outbox[-1].body).groups()
        data = {'uid': uid, 'token': token, 'new_password': 'Th1rd-Pass', 're_new_password': 'Th1rd-Pass'}
        self.send('post', '/auth/reset-password-confirm/', data, status=204)
        self.assertTrue(UserAccount.objects.get(pk=self.user.pk).check_password('Th1rd-Pass'))


class ComparisonTest(APITestCase):
    def check(self, status, data, path='/api/v1/categories/'):
        check_response('GET', path, SimpleNamespace(status_code=status, content=b'x', json=lambda: data))

    def test_differences_are_found(self):
        page = {'next': None, 'previous': None, 'count': 1, 'current_page': 1, 'total_pages': 1, 'page_size': 10}
        category = {'name': 'Home', 'slug': 'home', 'attributes': []}
        good = {'success': True, 'message': 'Success', 'data': [category], 'meta': {'pagination': page}}
        self.check(200, good)
        wrong = [
            (200, [category]),
            (200, {**good, 'data': [{**category, 'secret': 1}]}),
            (200, {**good, 'data': [{'name': 'Home', 'slug': 'home'}]}),
            (200, {key: value for key, value in good.items() if key != 'meta'}),
            (418, good),
            (429, {'detail': 'Slow down'}),
        ]
        for status, data in wrong:
            with self.subTest(status=status, data=data), self.assertRaises(AssertionError):
                self.check(status, data)

    def test_every_operation_is_complete(self):
        description, _ = get_description()
        names = []
        for path, operations in description['paths'].items():
            for method, operation in operations.items():
                with self.subTest(method=method, path=path):
                    names.append(operation['operationId'])
                    self.assertRegex(operation['operationId'], r'^\w+$')
                    self.assertTrue(operation.get('summary') and operation.get('description'))
                    self.assertTrue(operation['tags'])
        self.assertEqual(len(names), len(set(names)))
