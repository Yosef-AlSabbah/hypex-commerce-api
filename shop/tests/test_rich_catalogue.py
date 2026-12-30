import tempfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from PIL import Image
from rest_framework.test import APITestCase

from orders.services import cancel_order
from orders.tests.test_orders import create_coupon, create_shop, order
from shop.models import Category, Product, ProductVariant


def create_picture(name='picture.png'):
    content = BytesIO()
    Image.new('RGB', (4, 4), 'red').save(content, 'PNG')
    return SimpleUploadedFile(name, content.getvalue(), 'image/png')


class CategoryTest(APITestCase):
    def setUp(self):
        create_shop(self)
        self.clothes = Category.objects.create(name='Clothes')
        self.shoes = Category.objects.create(name='Shoes', parent=self.clothes)
        self.boots = Category.objects.create(name='Boots', parent=self.shoes)
        self.client.force_authenticate(self.staff)

    def patch(self, category, parent):
        url = reverse('api-v1:category-detail', args=[category.slug])
        return self.client.patch(url, {'parent': parent}, format='json')

    def test_a_category_contains_the_products_below_it(self):
        Product.objects.filter(pk=self.product.pk).update(category=self.boots)
        for slug, count in (('clothes', 1), ('shoes', 1), ('boots', 1), ('category', 0), ('unknown', 0)):
            response = self.client.get(reverse('api-v1:product-list'), {'category': slug})
            self.assertEqual(len(response.data['data']), count, slug)

    def test_the_tree(self):
        with self.assertNumQueries(1):
            tree = self.client.get(reverse('api-v1:category-tree')).data
        boots = {'name': 'Boots', 'slug': 'boots', 'children': []}
        shoes = {'name': 'Shoes', 'slug': 'shoes', 'children': [boots]}
        self.assertEqual(tree[1], {'name': 'Clothes', 'slug': 'clothes', 'children': [shoes]})
        self.assertEqual(len(tree), 2)

    def test_parents_are_checked(self):
        for parent in ('clothes', 'shoes', 'boots'):
            self.assertEqual(self.patch(self.clothes, parent).status_code, 400, parent)
        self.assertEqual(self.patch(self.boots, 'clothes').data['parent'], 'clothes')
        self.assertIsNone(self.patch(self.boots, None).data['parent'])

    def test_the_number_of_levels_is_limited(self):
        parent = self.boots
        for number in (4, 5):
            parent = Category.objects.create(name=f'Level {number}', parent=parent)
        url = reverse('api-v1:category-list')
        self.assertEqual(self.client.post(url, {'name': 'Level 6', 'parent': parent.slug}).status_code, 400)
        # Moving a category moves everything below it.
        self.assertEqual(self.patch(self.clothes, 'category').status_code, 400)

    def test_deleting_a_category_keeps_the_ones_below(self):
        self.client.delete(reverse('api-v1:category-detail', args=['shoes']))
        self.boots.refresh_from_db()
        self.assertIsNone(self.boots.parent)


class ImageTest(APITestCase):
    def setUp(self):
        create_shop(self)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        settings = override_settings(MEDIA_ROOT=folder.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.folder = Path(folder.name)
        self.url = reverse('api-v1:product-images-list', args=[self.product.slug])
        self.client.force_authenticate(self.seller)

    def upload(self, **data):
        return self.client.post(self.url, {'image': create_picture(), **data})

    def files(self):
        return [path for path in self.folder.rglob('*') if path.is_file()]

    def test_the_gallery(self):
        last = self.upload(position=2, alt_text='From behind')
        self.assertEqual(last.status_code, 201, last.data)
        first = self.upload(position=1).data
        self.assertEqual([image['id'] for image in self.client.get(self.url).data], [first['id'], last.data['id']])
        product = self.client.get(reverse('api-v1:product-detail', args=[self.product.slug])).data
        self.assertEqual(product['images'][1]['alt_text'], 'From behind')
        self.assertEqual(len(self.files()), 2)

        url = f'{self.url}{first["id"]}/'
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(self.client.patch(url, {'position': 5}).status_code, 200)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.put(url, {'image': create_picture()}).status_code, 200)
        self.assertEqual(len(self.files()), 2)  # The old file is gone.
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(len(self.files()), 1)

    def test_what_is_refused(self):
        script = SimpleUploadedFile('picture.svg', b'<svg xmlns="http://www.w3.org/2000/svg"/>', 'image/svg+xml')
        text = SimpleUploadedFile('picture.png', b'text', 'image/png')
        for image in (script, text):
            self.assertEqual(self.client.post(self.url, {'image': image}).status_code, 400)
        with patch('shop.models.ProductImage.MAX_BYTES', 10):
            self.assertEqual(self.upload().status_code, 400)
        with patch('shop.models.ProductImage.MAX_PER_PRODUCT', 0):
            self.assertEqual(self.upload().status_code, 400)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.upload().status_code, 403)
        self.assertEqual(self.files(), [])

    def test_a_picture_of_a_variant(self):
        red = ProductVariant.objects.create(product=self.product, options={'Color': 'Red'}, price=5)
        self.assertEqual(self.upload(variant_id=red.pk).data['variant_id'], red.pk)
        lamp = Product.objects.create(name='Other', category=self.category, price=1, stock=1, user=self.seller)
        foreign = ProductVariant.objects.create(product=lamp, options={'Color': 'Red'}, price=5)
        self.assertEqual(self.upload(variant_id=foreign.pk).status_code, 400)


class SaleTest(APITestCase):
    def setUp(self):
        create_shop(self)
        self.url = reverse('api-v1:product-detail', args=[self.product.slug])
        self.client.force_authenticate(self.seller)

    def test_the_price_before_a_sale(self):
        self.assertEqual(self.client.patch(self.url, {'compare_at_price': '100.00'}).status_code, 400)
        response = self.client.patch(self.url, {'price': '80', 'compare_at_price': '100'})
        self.assertEqual((response.data['price'], response.data['compare_at_price']), ('80.00', '100.00'))
        for on_sale, count in (('true', 1), ('false', 0)):
            products = self.client.get(reverse('api-v1:product-list'), {'on_sale': on_sale}).data['data']
            self.assertEqual(len(products), count)
        # A client that does not know the field ends the sale with the old price.
        self.assertIsNone(self.client.patch(self.url, {'price': '100'}).data['compare_at_price'])

    def test_a_product_shows_the_sale_of_its_cheapest_variant(self):
        ProductVariant.objects.create(
            product=self.product, options={'Size': 'S'}, price=50, compare_at_price=70, stock=1
        )
        large = ProductVariant.objects.create(product=self.product, options={'Size': 'L'}, price=60, stock=1)
        self.product.refresh_from_db()
        self.assertEqual((self.product.price, self.product.compare_at_price), (50, 70))
        large.price = 40
        large.save()
        self.product.refresh_from_db()
        self.assertEqual((self.product.price, self.product.compare_at_price), (Decimal(40), None))


class CouponPerCustomerTest(APITestCase):
    def test_a_customer_uses_a_coupon_once(self):
        create_shop(self)
        create_coupon(max_usage=5, max_usage_per_customer=1)
        self.client.force_authenticate(self.user)
        first = order(self.client, self.product, self.address, coupon_code='TEN')
        self.assertEqual(first.status_code, 201)
        again = order(self.client, self.product, self.address, coupon_code='TEN')
        self.assertEqual(again.status_code, 400)
        self.assertIn('already used', str(again.data))
        self.assertEqual(self.client.post(reverse('api-v1:coupon-apply-coupon'), {'code': 'TEN'}).status_code, 400)
        cancel_order(first.data['order_id'], user=self.user)  # A canceled order gives it back.
        self.assertEqual(order(self.client, self.product, self.address, coupon_code='TEN').status_code, 201)
