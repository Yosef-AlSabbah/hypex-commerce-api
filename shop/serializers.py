from django.core.exceptions import ValidationError as ModelValidationError
from django.db import transaction
from django.db.models import Avg, Count, Q
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from slugify import slugify

from .models import (
    Attribute,
    Category,
    Product,
    ProductAttribute,
    ProductImage,
    ProductVariant,
    Review,
    WishlistItem,
    clean_options,
)
from .recommender import Recommender

RECOMMENDED_PRODUCTS = 10


class AttributeSerializer(serializers.ModelSerializer):
    class Meta:
        model = Attribute
        fields = ['name', 'description']


class CategorySerializer(serializers.ModelSerializer):
    slug = serializers.ReadOnlyField()
    attributes = AttributeSerializer(many=True, read_only=True)
    parent = serializers.SlugRelatedField(
        slug_field='slug',
        queryset=Category.objects.all(),
        required=False,
        allow_null=True,
        help_text='The slug of the category above this one.',
    )

    class Meta:
        model = Category
        fields = ['name', 'slug', 'parent', 'attributes']

    def validate_parent(self, value):
        try:
            Category(pk=getattr(self.instance, 'pk', None), parent=value).clean()
        except ModelValidationError as error:
            raise serializers.ValidationError(error.message_dict['parent']) from error
        return value

    def validate_name(self, value):
        # The slug is made from the name and has to be unique.
        slug = slugify(value)
        if not slug:
            raise serializers.ValidationError('The name needs at least one letter or number.')
        if Category.objects.filter(slug=slug).exclude(pk=getattr(self.instance, 'pk', None)).exists():
            raise serializers.ValidationError('A category with this name already exists.')
        return value


class ProductAttributeSerializer(serializers.ModelSerializer):
    attribute = AttributeSerializer()

    class Meta:
        model = ProductAttribute
        fields = ['attribute', 'value']


class TagListField(serializers.ListField):
    """Tag names. Reads the tags that were already loaded with the product."""

    child = serializers.CharField(max_length=100)

    def get_attribute(self, product):
        return [tag.name for tag in product.tags.all()]


def check_compare_at_price(data, instance):
    """The price from before a sale is higher than the price. A new price that is higher ends the sale."""
    price = data.get('price', getattr(instance, 'price', None))
    before = data.get('compare_at_price', getattr(instance, 'compare_at_price', None))
    if before is not None and price is not None and before <= price:
        if data.get('compare_at_price') is not None:
            raise serializers.ValidationError({'compare_at_price': 'This has to be more than the price.'})
        data['compare_at_price'] = None


class CategoryTreeSerializer(serializers.Serializer):
    """Only describes the response. The view builds the tree itself, with one query for all levels."""

    name = serializers.CharField()
    slug = serializers.CharField()
    children = serializers.SerializerMethodField()

    @extend_schema_field({'type': 'array', 'items': {'$ref': '#/components/schemas/CategoryTree'}})
    def get_children(self, category):
        return category['children']


class ProductImageSerializer(serializers.ModelSerializer):
    variant_id = serializers.PrimaryKeyRelatedField(
        source='variant',
        queryset=ProductVariant.objects.all(),
        required=False,
        allow_null=True,
        help_text='The variant that the picture shows, or null.',
    )

    class Meta:
        model = ProductImage
        fields = ['id', 'image', 'alt_text', 'position', 'variant_id']

    def validate_image(self, value):
        if value.size > ProductImage.MAX_BYTES:
            raise serializers.ValidationError(f'A picture can have {ProductImage.MAX_BYTES // 1024**2} MB.')
        return value

    def validate_variant_id(self, value):
        if value and value.product_id != self.context['product'].pk:
            raise serializers.ValidationError('This is not a variant of the product.')
        return value

    def validate(self, data):
        if self.instance is None and self.context['product'].images.count() >= ProductImage.MAX_PER_PRODUCT:
            raise serializers.ValidationError(f'A product can have {ProductImage.MAX_PER_PRODUCT} pictures.')
        return data


class ProductVariantSerializer(serializers.ModelSerializer):
    options = serializers.DictField(
        child=serializers.CharField(max_length=100),
        help_text='What makes this variant different, like `{"Color": "Red", "Size": "M"}`. All variants of a '
        'product have the same option names.',
    )

    class Meta:
        model = ProductVariant
        fields = ['variant_id', 'options', 'sku', 'price', 'compare_at_price', 'stock', 'active']
        extra_kwargs = {'price': {'required': False, 'help_text': 'Default for a new variant: price of the product.'}}

    def validate(self, data):
        # The view has locked the product, so these checks also hold for requests at the same time.
        product = self.context['product']
        others = product.variants.exclude(pk=self.instance.pk) if self.instance else product.variants.all()
        if 'options' in data:
            try:
                data['options'] = clean_options(data['options'], others)
            except ModelValidationError as error:
                raise serializers.ValidationError(error.message_dict) from error
        if data.get('sku') and others.filter(sku=data['sku']).exists():
            raise serializers.ValidationError({'sku': 'Another variant of this product has this number.'})
        if self.instance is None:
            if others.count() >= ProductVariant.MAX_PER_PRODUCT:
                raise serializers.ValidationError(f'A product can have {ProductVariant.MAX_PER_PRODUCT} variants.')
            data.setdefault('price', product.price)
        check_compare_at_price(data, self.instance)
        return data


class ProductSerializer(serializers.ModelSerializer):
    category = serializers.SlugRelatedField(slug_field='slug', queryset=Category.objects.all(), write_only=True)
    category_detail = CategorySerializer(source='category', read_only=True)
    tags = TagListField(required=False)
    rating = serializers.SerializerMethodField()
    slug = serializers.ReadOnlyField()
    thumbnail = serializers.ImageField(
        allow_null=True, required=False, use_url=True, max_length=255, help_text="URL of the product thumbnail image."
    )
    detail_url = serializers.URLField(source='get_absolute_url', read_only=True)
    attributes = ProductAttributeSerializer(many=True, read_only=True)
    variants = serializers.SerializerMethodField(
        help_text='The variants that can be ordered. If there are any, `price` is the lowest price and `stock` the '
        'total of them, and both can only be changed there.'
    )
    images = ProductImageSerializer(many=True, read_only=True)
    attributes_data = serializers.ListField(child=serializers.DictField(), write_only=True, required=False)

    @extend_schema_field(serializers.DictField(child=serializers.FloatField()))
    def get_rating(self, obj):
        if not hasattr(obj, 'rating_count'):
            # A product that was not loaded with `with_details()`, for example a new one.
            rating = obj.reviews.aggregate(average=Avg('rating'), count=Count('pk'))
            return {"average": float(rating['average'] or 0), "count": rating['count']}
        return {"average": float(obj.rating_average or 0), "count": obj.rating_count}

    @extend_schema_field(ProductVariantSerializer(many=True))
    def get_variants(self, obj):
        active = [variant for variant in obj.variants.all() if variant.active]
        return ProductVariantSerializer(active, many=True, context=self.context).data

    def validate(self, data):
        check_compare_at_price(data, self.instance)
        return data

    def validate_attributes_data(self, value):
        attributes = {}
        for item in value:
            name = item.get('attribute_name')
            if not name or item.get('value') is None:
                continue
            if not isinstance(name, str) or len(name) > 100:
                raise serializers.ValidationError('An attribute name is a text of up to 100 characters.')
            if name in attributes:
                raise serializers.ValidationError(f'The attribute "{name}" was given more than once.')
            attributes[name] = item['value']
        return attributes

    def to_internal_value(self, data):
        if self.instance is None and 'category' not in data:
            raise serializers.ValidationError({'category': 'This field is required when creating a product.'})
        return super().to_internal_value(data)

    def create(self, validated_data):
        return self.save_with_relations(super().create, validated_data)

    @transaction.atomic
    def update(self, instance, validated_data):
        # Orders may have changed the stock since the product was loaded.
        current = Product.objects.select_for_update().get(pk=instance.pk)
        for field in ('price', 'compare_at_price', 'stock'):
            setattr(instance, field, getattr(current, field))
        if ProductVariant.objects.filter(product=instance).exists():
            for field in ('price', 'compare_at_price', 'stock'):
                if validated_data.pop(field, getattr(instance, field)) != getattr(instance, field):
                    raise serializers.ValidationError({field: 'This product has variants. Change it there.'})
        return self.save_with_relations(
            lambda data: super(ProductSerializer, self).update(instance, data), validated_data
        )

    @transaction.atomic
    def save_with_relations(self, save, validated_data):
        tags = validated_data.pop('tags', None)
        attributes = validated_data.pop('attributes_data', None)
        product = save(validated_data)
        if tags is not None:
            product.tags.set(tags)
        if attributes is not None:
            product.attributes.all().delete()
            for name, value in attributes.items():
                attribute, _ = Attribute.objects.get_or_create(name=name)
                ProductAttribute.objects.create(product=product, attribute=attribute, value=value)
        # The response has to show the new tags and attributes.
        product._prefetched_objects_cache = {}
        return product

    class Meta:
        model = Product
        fields = [
            'product_id',
            'name',
            'slug',
            'description',
            'price',
            'compare_at_price',
            'stock',
            'variants',
            'images',
            'thumbnail',
            'detail_url',
            'category',
            'category_detail',
            'tags',
            'rating',
            'attributes',
            'attributes_data',
        ]


class WishlistItemSerializer(serializers.ModelSerializer):
    product_id = serializers.PrimaryKeyRelatedField(source='product', queryset=Product.objects.all(), write_only=True)
    product = ProductSerializer(read_only=True)

    class Meta:
        model = WishlistItem
        fields = ['product_id', 'product', 'created']


class ReviewSerializer(serializers.ModelSerializer):
    user = serializers.ReadOnlyField(source='user.username')

    class Meta:
        model = Review
        fields = ['id', 'user', 'rating', 'comment', 'created']
        read_only_fields = ['created']


class ProductDetailSerializer(ProductSerializer):
    recommended_products = serializers.SerializerMethodField()
    reviews = serializers.SerializerMethodField()

    @extend_schema_field(ReviewSerializer(many=True))
    def get_reviews(self, obj):
        reviews = obj.reviews.select_related('user')
        return ReviewSerializer(reviews, many=True, context=self.context).data

    @extend_schema_field(ProductSerializer(many=True))
    def get_recommended_products(self, obj):
        """Products that were bought together with this one, then others with the same category or tags."""
        products = Recommender().suggest_products_for([obj], max_results=5)
        shown = [obj.pk, *(product.pk for product in products)]
        similar = (
            Product.in_stock.with_details()
            .filter(Q(category=obj.category) | Q(tags__in=obj.tags.all()))
            .exclude(pk__in=shown)
            .distinct()[: RECOMMENDED_PRODUCTS - len(products)]
        )
        return ProductSerializer([*products, *similar], many=True, context=self.context).data

    class Meta(ProductSerializer.Meta):
        fields = ProductSerializer.Meta.fields + ['recommended_products', 'reviews']
