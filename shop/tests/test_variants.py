from decimal import Decimal

from django.contrib.admin.sites import site
from django.core import mail
from django.test import RequestFactory, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from rest_framework.test import APIClient, APITestCase

from account.models import UserAccount
from orders.models import Order, OrderItem
from orders.services import cancel_order
from orders.tests.test_orders import create_address, create_shop, run_together
from payment.services import PaymentError, start_payment
from shop.admin import ProductVariantInline
from shop.models import Product, ProductVariant


def variant_url(product, variant=None):
    if variant:
        kwargs = {'product_slug': product.slug, 'variant_id': variant.pk}
        return reverse('api-v1:product-variants-detail', kwargs=kwargs)
    return reverse('api-v1:product-variants-list', kwargs={'product_slug': product.slug})


def create_variants(test):
    test.red = ProductVariant.objects.create(product=test.product, options={'Color': 'Red'}, sku='R', price=90, stock=3)
    test.blue = ProductVariant.objects.create(product=test.product, options={'Color': 'Blue'}, price=120, stock=4)
    test.product.refresh_from_db()


class VariantTestCase(APITestCase):
    def setUp(self):
        create_shop(self)
        self.cart_url = reverse('api-v1:cart-add', kwargs={'product_id': self.product.pk})

    def assertTotals(self, price, stock):
        self.product.refresh_from_db()
        self.assertEqual((self.product.price, self.product.stock), (Decimal(price), stock))


class ManageVariantsTest(VariantTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(self.seller)

    def create(self, options, **data):
        return self.client.post(variant_url(self.product), {'options': options, **data}, format='json')

    def test_the_product_shows_the_lowest_price_and_the_total_stock(self):
        response = self.create({'Size': 'M', 'Color': 'Red'}, stock=3, sku='RED-M')
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['price'], '100.00')  # The price of the product
        self.assertTotals(100, 3)

        second = self.create({'Color': 'Red', 'Size': 'L'}, stock=4, price='80')
        self.assertTotals(80, 7)
        url = reverse('api-v1:product-variants-detail', args=[self.product.slug, second.data['variant_id']])
        self.assertEqual(self.client.patch(url, {'active': False}).status_code, 200)
        self.assertTotals(100, 3)
        self.assertEqual(self.client.patch(url, {'active': True, 'stock': 1}).status_code, 200)
        self.assertTotals(80, 4)
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertTotals(100, 3)
        ProductVariant.objects.all().delete()
        self.assertTotals(100, 0)

    def test_options_are_checked(self):
        self.assertEqual(self.create({'Color': 'Red', 'Size': 'M'}, sku='A').status_code, 201)
        wrong = [
            {},
            {'Color': 'Red', 'Size': 'M'},
            {'size': 'm', 'COLOR': ' red '},
            {'Color': 'Blue'},
            {'Color': 'Blue', 'Material': 'Wool'},
            {'Color': 'Blue', 'Size': ''},
            {'Color': 'Blue', 'Size': ['M']},
            {str(number): 'x' for number in range(6)},
        ]
        for options in wrong:
            with self.subTest(options=options):
                response = self.create(options)
                self.assertEqual(response.status_code, 400)
                self.assertIn('options', response.data['errors'])
        self.assertIn('sku', self.create({'Color': 'Blue', 'Size': 'M'}, sku='A').data['errors'])
        self.assertIn('stock', self.create({'Color': 'Blue', 'Size': 'M'}, stock=-1).data['errors'])
        self.assertEqual(self.product.variants.count(), 1)

    def test_only_the_seller_and_staff_change_variants(self):
        create_variants(self)
        for user, expected in ((None, 401), (self.other, 403), (self.staff, 200), (self.seller, 200)):
            self.client.force_authenticate(user)
            response = self.client.patch(variant_url(self.product, self.red), {'stock': 1})
            self.assertEqual(response.status_code, expected, user)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.create({'Color': 'Green'}).status_code, 403)
        self.assertEqual(self.client.delete(variant_url(self.product, self.red)).status_code, 403)

    def test_a_variant_belongs_to_its_product(self):
        create_variants(self)
        own = Product.objects.create(name='Mine', category=self.category, price=1, stock=1, user=self.other)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.patch(variant_url(own, self.red), {'price': 1}).status_code, 404)

    def test_visitors_see_active_variants(self):
        create_variants(self)
        self.blue.active = False
        self.blue.save()
        self.assertEqual(len(self.client.get(variant_url(self.product)).data), 2)
        self.client.force_authenticate(None)
        self.assertEqual(len(self.client.get(variant_url(self.product)).data), 1)
        self.assertEqual(self.client.get(variant_url(self.product, self.blue)).status_code, 404)
        product = self.client.get(reverse('api-v1:product-detail', args=[self.product.slug])).data
        self.assertEqual([variant['options'] for variant in product['variants']], [{'Color': 'Red'}])

    def test_price_and_stock_are_changed_at_the_variants(self):
        create_variants(self)
        url = reverse('api-v1:product-detail', args=[self.product.slug])
        for data in ({'stock': 50}, {'price': 1}):
            self.assertEqual(self.client.patch(url, data).status_code, 400)
        # A client that sends everything back can still change the rest.
        response = self.client.patch(url, {'stock': 7, 'price': '90.00', 'description': 'New'})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTotals(90, 7)
        self.assertEqual(self.product.description, 'New')

    def test_the_admin_form_compares_the_variants_with_each_other(self):
        request = RequestFactory().get('/')
        request.user = UserAccount(is_superuser=True, is_staff=True, is_active=True)
        FormSet = ProductVariantInline(Product, site).get_formset(request, self.product)
        for second, valid in (('{"Color": "red"}', False), ('{"Size": "M"}', False), ('{"Color": "Blue"}', True)):
            data = {'variants-TOTAL_FORMS': 2, 'variants-INITIAL_FORMS': 0}
            for number, options in enumerate(('{"Color": "Red"}', second)):
                values = {'options': options, 'price': 5, 'stock': 1, 'active': 'on'}
                data.update({f'variants-{number}-{name}': value for name, value in values.items()})
            formset = FormSet(data, instance=self.product, prefix='variants')
            self.assertEqual(formset.is_valid(), valid, formset.errors)


class BuyVariantsTest(VariantTestCase):
    def setUp(self):
        super().setUp()
        create_variants(self)
        self.client.force_authenticate(self.user)

    def add(self, variant=None, quantity=1):
        data = {'quantity': quantity, **({'variant_id': str(variant.pk)} if variant else {})}
        return self.client.post(self.cart_url, data)

    def checkout(self):
        return self.client.post(reverse('api-v1:order-list'), {'address_id': self.address.pk})

    def cart(self):
        return self.client.get(reverse('api-v1:cart-list')).data

    def test_an_order_with_two_variants(self):
        self.add(self.red, 2)
        self.add(self.blue)
        cart = self.cart()
        self.assertEqual([item['variant']['options']['Color'] for item in cart['items']], ['Red', 'Blue'])
        self.assertEqual(cart['total_price']['without_discount'], 300)

        response = self.checkout()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['subtotal'], '300.00')
        red = next(item for item in response.data['items'] if item['sku'] == 'R')
        self.assertEqual((red['variant_options'], red['unit_price']), ({'Color': 'Red'}, '90.00'))
        self.assertTotals(90, 4)
        self.red.refresh_from_db()
        self.assertEqual(self.red.stock, 1)

        cancel_order(response.data['order_id'], user=self.user)
        self.red.refresh_from_db()
        self.assertEqual(self.red.stock, 3)
        self.assertTotals(90, 7)

    def test_an_order_keeps_what_was_bought(self):
        self.add(self.red)
        placed = Order.objects.get(pk=self.checkout().data['order_id'])
        self.client.force_authenticate(self.seller)
        self.assertEqual(self.client.delete(variant_url(self.product, self.red)).status_code, 204)
        self.red.refresh_from_db()  # It was ordered, so it is only hidden.
        self.assertFalse(self.red.active)
        cancel_order(placed.pk, user=self.user)
        self.red.refresh_from_db()
        self.assertEqual(self.red.stock, 3)

        ProductVariant.objects.filter(pk=self.red.pk).delete()
        item = placed.items.get()
        self.assertEqual((item.title, item.unit_price), ('Lamp (Color: Red)', 90))

    def test_a_variant_has_to_be_chosen(self):
        response = self.add()
        self.assertEqual(response.status_code, 400)
        self.assertIn('variant_id', response.data)
        self.blue.active = False
        self.blue.save()
        self.assertEqual(self.add(self.blue).status_code, 400)
        self.assertEqual(self.cart()['items'], [])

    def test_the_stock_of_the_variant_counts(self):
        self.add(self.red, 4)  # The product has 7.
        response = self.checkout()
        self.assertEqual(response.status_code, 400)
        self.assertIn('Lamp (Color: Red)', str(response.data))
        self.assertTotals(90, 7)

    def test_variants_that_were_added_later(self):
        """What was put in the cart or ordered before is not sold without a choice."""
        ProductVariant.objects.all().delete()
        self.add()
        old = Order.objects.create(user=self.user)
        OrderItem.objects.create(order=old, product=self.product)
        create_variants(self)

        self.assertTrue(self.cart()['items'][0]['variant_needed'])
        response = self.checkout()
        self.assertEqual(response.status_code, 400)
        self.assertIn('Choose a variant of Lamp', str(response.data))
        with self.assertRaisesMessage(PaymentError, 'Choose a variant of Lamp'):
            start_payment(old, 'http://testserver/')
        self.assertTotals(90, 7)

    def test_an_item_from_before_the_variants_returns_to_no_variant(self):
        ProductVariant.objects.all().delete()
        Product.objects.update(stock=5)
        self.add()
        placed = self.checkout().data['order_id']
        create_variants(self)
        cancel_order(placed, user=self.user)
        self.assertTotals(90, 7)

    def test_remove_from_the_cart(self):
        url = reverse('api-v1:cart-remove', kwargs={'product_id': self.product.pk})
        self.add(self.red)
        self.add(self.blue)
        self.client.delete(f'{url}?variant_id={self.red.pk}')
        self.assertEqual([item['variant']['options']['Color'] for item in self.cart()['items']], ['Blue'])
        self.add(self.red)
        self.client.delete(url)
        self.assertEqual(self.cart()['items'], [])

    def test_recommendations_with_a_variant_in_the_cart(self):
        self.add(self.red)
        self.assertEqual(self.client.get(reverse('api-v1:product-recommendations')).status_code, 200)

    @override_settings(LOW_STOCK_THRESHOLD=2)
    def test_the_seller_hears_which_variant_runs_out(self):
        self.add(self.red)
        self.add(self.blue)
        with self.captureOnCommitCallbacks(execute=True):
            self.checkout()
        body = next(message.body for message in mail.outbox if message.subject == 'Low stock')
        self.assertIn('Lamp (Color: Red): 2 left', body)
        self.assertNotIn('Blue', body)


@skipUnlessDBFeature('has_select_for_update')
class ConcurrentVariantTest(TransactionTestCase):
    def setUp(self):
        create_shop(self)
        create_variants(self)

    def test_the_last_unit_is_sold_once(self):
        ProductVariant.objects.filter(pk=self.red.pk).update(stock=1)
        buyers = []
        for number in range(4):
            user = UserAccount.objects.create_user(username=f'user{number}', email=f'{number}@example.com')
            client = APIClient()
            client.force_authenticate(user)
            url = reverse('api-v1:cart-add', kwargs={'product_id': self.product.pk})
            client.post(url, {'variant_id': str(self.red.pk)})
            # Everybody also wants the other one, chosen in a different order.
            client.post(url, {'variant_id': str(self.blue.pk)})
            buyers.append((client, create_address(user)))
        statuses = run_together(
            lambda buyer: buyer[0].post(reverse('api-v1:order-list'), {'address_id': buyer[1].pk}).status_code, buyers
        )
        self.assertEqual(sorted(statuses), [201, 400, 400, 400])
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 3)
        self.assertEqual(ProductVariant.objects.get(pk=self.blue.pk).stock, 3)

    def test_the_same_variant_is_created_once(self):
        client = APIClient()
        client.force_authenticate(self.seller)
        statuses = run_together(
            lambda color: (
                client.post(
                    variant_url(self.product), {'options': {'Color': color}, 'stock': 1}, format='json'
                ).status_code
            ),
            ['Green', 'green', 'GREEN', 'Green'],
        )
        self.assertEqual(sorted(statuses), [201, 400, 400, 400])
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 8)
