"""Creating and paying for orders. Everything that changes stock, coupons or money goes through here."""

import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from coupons.models import Coupon
from payment.models import Payment
from shop.models import Product, ProductVariant

from .models import Order, OrderItem, OrderStatusChange, round_money
from .tasks import send_low_stock_email, send_order_confirmation_email, send_order_status_email

logger = logging.getLogger(__name__)


class InsufficientStock(Exception):
    def __init__(self, product_name):
        self.product_name = product_name
        self.message = f"Not enough stock for {product_name}."
        super().__init__(self.message)


class VariantNeeded(InsufficientStock):
    """The product has variants, and nobody knows which one is meant."""

    def __init__(self, product_name):
        super().__init__(product_name)
        self.message = f'Choose a variant of {product_name}.'


def lock_articles(keys, strict=True):
    """
    Lock what is about to be bought or returned, and return it by key.

    A key is a product id and a variant id, which is None for a product without variants. The article is
    the variant or the product: both have a price and a stock. Unknown keys are left out. A product with variants
    needs a variant id: without one it is left out too, or raises VariantNeeded if `strict` is set.

    Must run in a transaction. Only the products are locked, always in the same order, so that concurrent
    orders wait for each other instead of blocking forever. Nobody changes a variant without that lock.
    """
    product_ids = {product_id for product_id, _ in keys}
    products = Product.objects.select_for_update().filter(pk__in=product_ids).order_by('pk').in_bulk()
    variants = {}
    for variant in ProductVariant.objects.filter(product__in=product_ids):
        variants.setdefault(variant.product_id, {})[variant.pk] = variant

    articles = {}
    for product_id, variant_id in keys:
        product = products.get(product_id)
        if product is None:
            continue
        if variant_id is None:
            if product_id not in variants:
                articles[product_id, None] = product
            elif strict:
                raise VariantNeeded(product.name)
        elif variant_id in variants.get(product_id, {}):
            variant = variants[product_id][variant_id]
            variant.product = product
            articles[product_id, variant_id] = variant
    return articles


def save_stock(articles):
    products = [article for (_, variant_id), article in articles.items() if variant_id is None]
    variants = [article for (_, variant_id), article in articles.items() if variant_id is not None]
    Product.objects.bulk_update(products, ['stock'])
    if variants:
        ProductVariant.objects.bulk_update(variants, ['stock'])
        ProductVariant.update_products({variant.product_id for variant in variants})


def find_shortage(articles, quantities):
    """Raise InsufficientStock for the first article that cannot be delivered."""
    for key, quantity in quantities.items():
        article = articles.get(key)
        if article is None or not getattr(article, 'active', True):
            raise InsufficientStock('a product that is no longer available')
        if article.stock < quantity:
            raise InsufficientStock(f'{article.product.name} ({article.name})' if key[1] else article.name)


def take_stock(quantities):
    """
    Take units from the stock and return the locked articles, see `lock_articles()`.

    `quantities` maps the keys of articles to numbers of units. Must run in a transaction.
    """
    articles = lock_articles(quantities)
    find_shortage(articles, quantities)
    for key, article in articles.items():
        article.stock -= quantities[key]
    save_stock(articles)

    limit = settings.LOW_STOCK_THRESHOLD
    low = [key for key, article in articles.items() if article.stock <= limit < article.stock + quantities[key]]
    if low:
        products = [str(product_id) for product_id, variant_id in low if variant_id is None]
        variants = [str(variant_id) for _, variant_id in low if variant_id is not None]
        transaction.on_commit(lambda: send_low_stock_email.delay(products, variants), robust=True)
    return articles


def order_quantities(order):
    """The number of ordered units by article, see `lock_articles()`."""
    quantities = {}
    for item in order.items.all():
        if item.product_id is None or (item.variant_options and item.variant_id is None):
            raise InsufficientStock(item.title)
        key = item.product_id, item.variant_id
        quantities[key] = quantities.get(key, 0) + item.quantity
    return quantities


def check_stock(order):
    """Raise InsufficientStock if the order could not be delivered now. Reserves nothing."""
    with transaction.atomic():
        articles = lock_articles(quantities := order_quantities(order))
        find_shortage(articles, quantities)


def reserve_stock(order):
    """Take the items of an order from the stock, unless that has already happened."""
    if not order.stock_reserved:
        take_stock(order_quantities(order))
        order.stock_reserved = True


def release_stock(order):
    """Put the items of an order back into the stock."""
    if not order.stock_reserved:
        return
    quantities = {}
    for item in order.items.exclude(product=None):
        key = item.product_id, item.variant_id
        quantities[key] = quantities.get(key, 0) + item.quantity
    # Units of a deleted variant, or from before the product got variants, belong to no article any more.
    articles = lock_articles(quantities, strict=False)
    for key, article in articles.items():
        article.stock += quantities[key]
    save_stock(articles)
    if len(articles) < len(quantities):
        logger.warning('Some items of order %s could not be put back into the stock.', order.pk)
    order.stock_reserved = False


def change_status(order, status, user=None, note=''):
    """
    Save a new status together with everything that follows from it, and add it to the history.

    Must run in a transaction that has locked the order. Raises ValidationError if the change is not
    possible. `user` is the person who made the change, if it was not the system.
    """
    previous = order.status
    if status == previous:
        order.save()
        return
    if previous == Order.Status.CANCELED:
        # Its stock and coupon may already be used by somebody else.
        raise ValidationError({'status': 'A canceled order cannot be opened again.'})

    if status == Order.Status.CANCELED:
        if previous not in (Order.Status.SHIPPED, Order.Status.DELIVERED):
            # After that, the items are not in the warehouse. Staff correct the stock when they return.
            release_stock(order)
        if order.coupon_id:
            Coupon.objects.filter(pk=order.coupon_id, usage_count__gt=0).update(usage_count=F('usage_count') - 1)
    else:
        try:
            reserve_stock(order)
        except InsufficientStock as error:
            raise ValidationError({'status': error.message}) from error

    order.status = status
    order.save()
    OrderStatusChange.objects.create(order=order, status=status, user=user, note=note)
    if status in (Order.Status.SHIPPED, Order.Status.CANCELED):
        transaction.on_commit(lambda: send_order_status_email.delay(str(order.pk), status), robust=True)


CUSTOMER_CAN_CANCEL = (Order.Status.PENDING, Order.Status.PAID)


@transaction.atomic
def cancel_order(order_id, user=None, note=''):
    """
    Cancel an order. Customers can do that until it is prepared for shipping, and staff at any time.
    Received payments are marked for a review, because somebody has to send the money back.
    """
    order = Order.objects.select_for_update().get(pk=order_id)
    if order.status == Order.Status.CANCELED:
        return order  # A repeated request
    if not (user and user.is_staff) and order.status not in CUSTOMER_CAN_CANCEL:
        raise ValidationError('This order can no longer be canceled. Please contact us.')
    paid = order.payments.filter(status=Payment.Status.PAID).update(
        status=Payment.Status.REVIEW, note='The order was canceled. Refund it.'
    )
    if paid:
        logger.warning('Order %s was canceled after it was paid. A refund is due.', order.pk)
    change_status(order, Order.Status.CANCELED, user=user, note=note)
    return order


@transaction.atomic
def delete_order(order):
    """Delete an order that nobody paid for, and put its items back into the stock."""
    order = Order.objects.select_for_update().get(pk=order.pk)
    if order.payments.filter(status__in=(Payment.Status.PAID, Payment.Status.REVIEW, Payment.Status.REFUNDED)).exists():
        raise ValidationError('An order with payments cannot be deleted. Cancel it instead.')
    if order.status == Order.Status.PENDING:
        release_stock(order)
    order.delete()


def get_unpaid_checkouts():
    """
    Orders from the checkout that nobody paid. Orders without a history are left out: staff made them by hand,
    or they are older than the history, and nobody expects that they are canceled all at once.
    """
    placed = OrderStatusChange.objects.filter(order=OuterRef('pk'), status=Order.Status.PENDING)
    return Order.objects.filter(Exists(placed), status=Order.Status.PENDING)


def cancel_unpaid_orders():
    """Cancel orders that were not paid in time, so that others can buy the items. Returns their number."""
    if not settings.UNPAID_ORDER_HOURS:
        return 0
    now = timezone.now()
    deadline = now - timedelta(hours=settings.UNPAID_ORDER_HOURS)
    # Somebody may be on the payment page right now. Starting new payments cannot keep an order forever.
    paying = Payment.objects.filter(
        order=OuterRef('pk'), status=Payment.Status.PENDING, created__gt=now - timedelta(hours=1)
    )
    unpaid = (
        get_unpaid_checkouts()
        .filter(
            ~Exists(paying) | Q(order_date__lt=deadline - timedelta(hours=2)),
            order_date__lt=deadline,
        )
        .exclude(payment_status=Order.PaymentStatus.SUCCESS)
    )

    canceled = 0
    for order_id in list(unpaid.values_list('pk', flat=True)):
        # One transaction for each, so that a problem with one order does not affect the others.
        with transaction.atomic():
            order = unpaid.select_for_update(of=('self',)).filter(pk=order_id).first()
            if order:
                change_status(order, Order.Status.CANCELED, note='Not paid in time')
                canceled += 1
    return canceled


def check_unpaid_orders(user):
    """Unpaid orders keep items away from other customers, so nobody can have many of them."""
    if not settings.MAX_UNPAID_ORDERS or user.is_staff:
        return
    # Locked, so that concurrent requests are counted one after the other.
    get_user_model().objects.select_for_update(no_key=True).get(pk=user.pk)
    if get_unpaid_checkouts().filter(user=user).count() >= settings.MAX_UNPAID_ORDERS:
        raise ValidationError('You have too many unpaid orders. Please pay or cancel them first.')


def use_coupon(coupon, subtotal, user):
    """Count one use of the coupon. The row is locked, so the usage limit also holds for concurrent orders."""
    coupon = Coupon.objects.select_for_update().get(pk=coupon.pk)
    error = coupon.get_error(subtotal, user)
    if error:
        raise ValidationError({'coupon_code': error})
    coupon.increment_usage_count()
    return coupon


@transaction.atomic
def create_order(user, cart, address, coupon=None, idempotency_key=None):
    """Create an order from the cart, take the items from the stock and empty the cart."""
    quantities = {(item['product'].pk, item['variant'] and item['variant'].pk): item['quantity'] for item in cart}
    if not quantities:
        raise ValidationError('Your cart is empty.')
    check_unpaid_orders(user)

    try:
        articles = take_stock(quantities)
    except InsufficientStock as error:
        raise ValidationError(error.message) from error

    items = []
    for key, quantity in quantities.items():
        article = articles[key]
        chosen = {'product': article.product, 'variant': article} if key[1] else {'product': article}
        item = OrderItem(**chosen, quantity=quantity)
        item.remember_product()
        items.append(item)
    subtotal = sum(item.price for item in items)
    if coupon:
        coupon = use_coupon(coupon, subtotal, user)

    order = Order.objects.create(
        user=user,
        address=address,
        coupon=coupon,
        shipping_cost=round_money(settings.SHIPPING_FLAT_RATE),
        tax_amount=round_money(subtotal * settings.TAX_RATE),
        stock_reserved=True,
        idempotency_key=idempotency_key,
    )
    for item in items:
        item.order = order
    OrderItem.objects.bulk_create(items)
    order.calculate_total_payable()
    order.save()
    OrderStatusChange.objects.create(order=order, status=order.status, user=user)

    cart.clear()
    # A mail server or queue that is down must not make a finished order look like a failure.
    transaction.on_commit(lambda: send_order_confirmation_email.delay(str(order.pk)), robust=True)
    return order
