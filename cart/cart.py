from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings

from coupons.models import Coupon
from shop.models import Product

CENT = Decimal('0.01')


class Cart:
    """
    Shopping cart stored in the session.

    The session holds quantities by product id, or by "<product id>:<variant id>" for a product with
    variants. Names, prices and stock are always read from the database, so the cart shows what the
    customer would really pay.
    """

    def __init__(self, request):
        self.session = request.session
        cart = self.session.get(settings.CART_SESSION_ID)
        if not cart:
            cart = self.session[settings.CART_SESSION_ID] = {}
        self.cart = cart
        self.coupon_id = self.session.get('coupon_id')
        self._products = None

    @property
    def products(self):
        """The products in the cart by id. Products that were deleted in the meantime are left out."""
        if self._products is None:
            products = Product.objects.with_details().filter(product_id__in=self.product_ids)
            self._products = {str(product.product_id): product for product in products}
        return self._products

    @property
    def product_ids(self):
        return {key.partition(':')[0] for key in self.cart}

    @staticmethod
    def get_key(product, variant=None):
        return f'{product.product_id}:{variant.pk}' if variant else str(product.product_id)

    def add(self, product, quantity=1, override_quantity=False, variant=None):
        """Add a product or one of its variants, or replace the quantity if `override_quantity` is set."""
        item = self.cart.setdefault(self.get_key(product, variant), {'quantity': 0})
        item['quantity'] = quantity if override_quantity else item['quantity'] + quantity
        item['price'] = str((variant or product).price)
        self.save()

    def quantity_of(self, product, variant=None):
        return self.cart.get(self.get_key(product, variant), {}).get('quantity', 0)

    def remove(self, product, variant_id=None):
        """Remove one variant, or the product with everything that was chosen of it."""
        product_id = str(product.product_id)
        for key in list(self.cart):
            if key == f'{product_id}:{variant_id}' or (variant_id is None and key.partition(':')[0] == product_id):
                del self.cart[key]
                self.save()

    def __iter__(self):
        """
        Yield a dictionary with the product, variant, price, quantity and total price of every item.

        The variant is None for a product without variants. That can also be a product that got variants
        after it was put in the cart: the customer still has to choose one, and cannot order it before.
        """
        for key, item in self.cart.items():
            product_id, _, variant_id = key.partition(':')
            product = self.products.get(product_id)
            variant = None
            if product is not None and variant_id:
                active = {str(variant.pk): variant for variant in product.variants.all() if variant.active}
                variant = active.get(variant_id)
            if product is None or (variant_id and variant is None):
                continue  # Not sold any more
            price = (variant or product).price
            yield {
                'product': product,
                'variant': variant,
                'quantity': item['quantity'],
                'price': price,
                'total_price': price * item['quantity'],
            }

    def __len__(self):
        """The total number of units in the cart."""
        return sum(item['quantity'] for item in self)

    def get_total_price(self):
        return sum((item['total_price'] for item in self), Decimal(0))

    def save(self):
        self.session.modified = True
        self._products = None

    def clear(self):
        """Remove the items and the coupon."""
        self.session.pop(settings.CART_SESSION_ID, None)
        self.session.pop('coupon_id', None)
        self.cart = {}
        self.coupon_id = None
        self.save()

    @property
    def coupon(self):
        """The coupon applied to this cart, or None. It may have expired since it was applied."""
        if self.coupon_id:
            return Coupon.objects.filter(id=self.coupon_id, active=True).first()
        return None

    def get_discount(self, coupon=None):
        """The discount given by `coupon`, or by the coupon applied to this cart."""
        coupon = coupon or self.coupon
        if coupon is None:
            return Decimal(0)
        discount = self.get_total_price() * coupon.discount / Decimal(100)
        return discount.quantize(CENT, rounding=ROUND_HALF_UP)

    def get_total_price_after_discount(self):
        return self.get_total_price() - self.get_discount()
