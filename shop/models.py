import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Avg, Count, Max, Min, OuterRef, Subquery, Sum
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone
from slugify import slugify
from taggit.managers import TaggableManager

from .custom_taggit import CustomTaggedItem
from .utils import product_upload_to_unique


def describe_options(options):
    """The options of a variant in one line: "Color: Red, Size: M"."""
    return ', '.join(f'{name}: {value}' for name, value in sorted(options.items()))


def clean_options(options, others):
    """
    Check the options of a variant against the other variants of the product, and return them in a uniform way.

    All variants of a product need the same option names and different values. Capital letters make no
    difference, because customers could not tell "red" from "Red".
    """
    if not isinstance(options, dict) or not 1 <= len(options) <= 5:
        raise ValidationError({'options': 'Between 1 and 5 options are needed, like {"Color": "Red"}.'})
    cleaned = {}
    for name, value in options.items():
        name = name.strip()
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100 or not 1 <= len(name) <= 50:
            raise ValidationError(
                {'options': 'An option has a name of up to 50 characters and a text of up to 100 characters.'}
            )
        cleaned[name] = value.strip()

    def key(options):
        return {name.casefold(): value.casefold() for name, value in options.items()}

    wanted = key(cleaned)
    if len(wanted) != len(options):
        raise ValidationError({'options': 'Every option can be given only once.'})
    for other in others:
        existing = key(other.options)
        if existing.keys() != wanted.keys():
            names = ', '.join(sorted(other.options))
            raise ValidationError({'options': f'All variants of a product have the same options. Here: {names}.'})
        if existing == wanted:
            raise ValidationError({'options': 'There is already a variant with these options. It may be inactive.'})
    return dict(sorted(cleaned.items()))


class SluggedModel(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=100, unique=True)

    class Meta:
        abstract = True


class Category(SluggedModel):
    attributes = models.ManyToManyField('Attribute', blank=True, related_name='categories')
    parent = models.ForeignKey(
        'self',
        related_name='children',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text='The category above this one. Its products include those of this category.',
    )

    MAX_DEPTH = 5

    class Meta:
        verbose_name = "Category"
        verbose_name_plural = "Categories"
        indexes = [
            models.Index(fields=['slug']),
            models.Index(fields=['name']),
        ]
        ordering = ["name"]

    def save(self, *args, **kwargs):
        """
        Auto-generate slug if not set or if name has changed.
        """
        self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def clean(self):
        """Refuse a parent that would make a circle or too many levels."""
        children = get_children()
        if self.parent_id and self.pk and self.parent_id in get_descendants([self.pk], children):
            raise ValidationError({'parent': 'A category cannot be below itself.'})
        parents = {child: parent for parent, group in children.items() for child in group}
        above, current = 0, self.parent_id
        while current:
            above, current = above + 1, parents.get(current)
        below, level = 0, [self.pk]
        while self.pk and (level := [child for parent in level for child in children.get(parent, ())]):
            below += 1
        if self.parent_id and above + 1 + below > self.MAX_DEPTH:
            raise ValidationError({'parent': f'Categories can have {self.MAX_DEPTH} levels.'})

    def get_absolute_url(self):
        return reverse('api-v1:category-detail', kwargs={'slug': self.slug})

    def __str__(self):
        return f"Category: {self.name}"


def get_children():
    """The ids of the categories directly below each category. There are few, so one query reads them all."""
    children = {}
    for pk, parent in Category.objects.exclude(parent=None).order_by().values_list('pk', 'parent'):
        children.setdefault(parent, []).append(pk)
    return children


def get_descendants(category_ids, children=None):
    """These categories and all categories below them, as a set of ids."""
    children = get_children() if children is None else children
    found, waiting = set(), list(category_ids)
    while waiting:
        pk = waiting.pop()
        if pk not in found:
            found.add(pk)
            waiting.extend(children.get(pk, ()))
    return found


COMPARE_AT_PRICE = {
    'max_digits': 10,
    'decimal_places': 2,
    'null': True,
    'blank': True,
    'help_text': 'The higher price from before a sale, to show next to the price. Empty without a sale.',
}


class ProductQuerySet(models.QuerySet):
    def with_details(self):
        """Load everything that ProductSerializer shows, with the same number of queries for any list."""
        reviews = Review.objects.filter(product=OuterRef('pk')).order_by().values('product')
        return (
            self.select_related('category__parent')
            .prefetch_related('category__attributes', 'tags', 'attributes__attribute', 'variants', 'images')
            .annotate(
                rating_average=Subquery(reviews.annotate(value=Avg('rating')).values('value')),
                rating_count=Coalesce(Subquery(reviews.annotate(value=Count('pk')).values('value')), 0),
            )
        )

    def by_popularity(self, days=30):
        """The products that sold most in the last days, and then the newest."""
        from orders.models import Order, OrderItem

        sold = (
            OrderItem.objects.filter(
                product=OuterRef('pk'),
                order__status__in=Order.PAID_STATUSES,
                order__order_date__gt=timezone.now() - timedelta(days=days),
            )
            .order_by()
            .values('product')
            .annotate(units=Sum('quantity'))
            .values('units')
        )
        return self.annotate(sold=Coalesce(Subquery(sold), 0)).order_by('-sold', '-created')


class InStockManager(models.Manager.from_queryset(ProductQuerySet)):
    def get_queryset(self):
        return super().get_queryset().filter(stock__gt=0)


class Product(SluggedModel):
    product_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    description = models.TextField()
    price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal(0))])
    compare_at_price = models.DecimalField(**COMPARE_AT_PRICE)
    stock = models.IntegerField(validators=[MinValueValidator(0)])
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    thumbnail = models.ImageField(null=True, blank=True, upload_to=product_upload_to_unique)
    category = models.ForeignKey(
        Category,
        related_name="products",
        on_delete=models.CASCADE,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name="products",
        on_delete=models.CASCADE,
    )
    objects = ProductQuerySet.as_manager()
    in_stock = InStockManager()
    tags = TaggableManager(through=CustomTaggedItem)

    class Meta:
        verbose_name = "Product"
        verbose_name_plural = "Products"
        indexes = [
            models.Index(fields=['slug']),
            models.Index(fields=['name']),
            models.Index(fields=['category']),
        ]
        ordering = ["name"]

    def save(self, *args, **kwargs):
        """
        Auto-generate slug if not set or if name has changed.
        Includes the current date to ensure uniqueness.
        Handles duplicate slugs by appending a unique identifier.
        """
        from datetime import date

        from django.utils.crypto import get_random_string

        # Leave room for the date and a unique suffix.
        base_slug = f"{slugify(self.name, max_length=80)}-{date.today().strftime('%Y-%m-%d')}"
        if not self.slug:
            self.slug = base_slug
        else:
            try:
                existing = self.__class__.objects.get(pk=self.pk)
            except self.__class__.DoesNotExist:
                existing = None
            if existing and self.name != existing.name:
                self.slug = base_slug

        # Ensure slug uniqueness
        while self.__class__.objects.filter(slug=self.slug).exclude(pk=self.pk).exists():
            self.slug = f"{base_slug}-{get_random_string(6)}"

        super().save(*args, **kwargs)

    @property
    def has_variants(self):
        # Reads the variants that `with_details()` has already loaded.
        return bool(self.variants.all())

    def get_absolute_url(self):
        return reverse('api-v1:product-detail', kwargs={'slug': self.slug})

    def __str__(self):
        return f"Product: {self.name} (ID: {self.product_id})"


class ProductVariant(models.Model):
    """
    A version of a product that is sold separately, for example "Color: Red, Size: M".

    Products without variants are sold with their own price and stock. As soon as a product has variants,
    these count instead, and the product shows the lowest price and the total stock of the active ones, so
    that lists can still filter and sort by them. A signal keeps that up to date for single changes, and
    code that writes several rows at once has to call `update_products()`.

    To change a variant, lock its product first. Orders do the same, so nobody works with old numbers.
    """

    MAX_PER_PRODUCT = 100

    variant_id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product = models.ForeignKey(Product, related_name='variants', on_delete=models.CASCADE)
    options = models.JSONField(help_text='What makes this variant different, like {"Color": "Red", "Size": "M"}.')
    sku = models.CharField('SKU', max_length=64, blank=True, help_text="The seller's own article number.")
    price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal(0))])
    compare_at_price = models.DecimalField(**COMPARE_AT_PRICE)
    stock = models.PositiveIntegerField(default=0)
    active = models.BooleanField(default=True, help_text='Only active variants are shown and can be ordered.')
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Product variant'
        ordering = ['created', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['product', 'options'], name='unique_product_variant_options'),
            models.UniqueConstraint(
                fields=['product', 'sku'], condition=~models.Q(sku=''), name='unique_product_variant_sku'
            ),
        ]

    @property
    def name(self):
        return describe_options(self.options)

    @classmethod
    def update_products(cls, product_ids):
        """Set the price and stock of these products to those of their active variants."""
        totals = {
            row['product']: row
            for row in cls.objects.filter(product__in=product_ids, active=True)
            .order_by()
            .values('product')
            .annotate(lowest=Min('price'), units=Sum('stock'))
        }
        for product_id in sorted(product_ids):
            row = totals.get(product_id)
            values = {'stock': 0}  # Without an active variant there is nothing to sell. The price stays.
            if row:
                cheapest = cls.objects.filter(product=product_id, active=True, price=row['lowest'])
                before = cheapest.aggregate(before=Max('compare_at_price'))['before']
                values = {'price': row['lowest'], 'compare_at_price': before, 'stock': row['units']}
            Product.objects.filter(pk=product_id).update(**values)

    def __str__(self):
        return f'{self.product.name} ({self.name})'


class ProductImage(models.Model):
    """A picture in the gallery of a product. The thumbnail for lists is a field of the product."""

    MAX_PER_PRODUCT = 10
    MAX_BYTES = 5 * 1024 * 1024

    product = models.ForeignKey(Product, related_name='images', on_delete=models.CASCADE)
    variant = models.ForeignKey(
        ProductVariant,
        related_name='images',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text='The variant that the picture shows. Empty if it is about the whole product.',
    )
    image = models.ImageField(upload_to=product_upload_to_unique)
    alt_text = models.CharField(
        max_length=200, blank=True, help_text='What the picture shows, for people who cannot see it.'
    )
    position = models.PositiveSmallIntegerField(default=0, help_text='Pictures with a lower number come first.')
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = 'Product image'
        ordering = ['position', 'pk']

    def __str__(self):
        return f'Image {self.pk} of {self.product.name}'


class Review(models.Model):
    product = models.ForeignKey(Product, related_name="reviews", on_delete=models.CASCADE)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name="reviews", on_delete=models.CASCADE)
    rating = models.PositiveSmallIntegerField(
        validators=[
            MinValueValidator(1),
            MaxValueValidator(5),
        ]
    )
    comment = models.TextField(blank=True, null=True)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Review"
        verbose_name_plural = "Reviews"
        ordering = ["-created"]
        indexes = [
            models.Index(fields=['product']),
            models.Index(fields=['user']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'product'],
                name='unique_user_product_review',
                violation_error_message='A user can only leave one review per product.',
            )
        ]

    def save(self, *args, **kwargs):
        from django.core.exceptions import ValidationError

        from orders.models import Order

        if self._state.adding:
            bought = self.product.order_items.filter(order__user=self.user, order__status__in=Order.PAID_STATUSES)
            if not bought.exists():
                raise ValidationError("You can only review products you have purchased.")

        super().save(*args, **kwargs)

    def __str__(self):
        return f"Review by {self.user} for {self.product} - {self.rating} stars"


class WishlistItem(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, related_name='wishlist', on_delete=models.CASCADE)
    product = models.ForeignKey(Product, related_name='+', on_delete=models.CASCADE)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created', '-pk']
        constraints = [
            models.UniqueConstraint(fields=['user', 'product'], name='unique_user_wishlist_product'),
        ]

    def __str__(self):
        return f'{self.product.name} on the wishlist of {self.user}'


class Attribute(models.Model):
    name = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True, null=True)

    def __str__(self):
        return self.name


class ProductAttribute(models.Model):
    product = models.ForeignKey(Product, related_name='attributes', on_delete=models.CASCADE)
    attribute = models.ForeignKey(Attribute, on_delete=models.CASCADE)
    value = models.JSONField()

    class Meta:
        unique_together = ('product', 'attribute')
        indexes = [
            models.Index(fields=['product']),
            models.Index(fields=['attribute']),
        ]

    def __str__(self):
        return f"{self.product.name} - {self.attribute.name}: {self.value}"
