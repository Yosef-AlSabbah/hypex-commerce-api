from drf_spectacular.utils import extend_schema_field, inline_serializer
from rest_framework import serializers

from shop.serializers import ProductSerializer, ProductVariantSerializer


class CartSerializer(serializers.Serializer):
    class CartItemSerializer(serializers.Serializer):
        product = ProductSerializer()
        variant = ProductVariantSerializer(
            allow_null=True, help_text='The chosen variant. Null for a product without variants.'
        )
        variant_needed = serializers.BooleanField(
            help_text='The product got variants after it was added. Remove it and choose one before you order.'
        )
        quantity = serializers.IntegerField(min_value=1)  # Ensure quantity is at least 1
        total_price = serializers.DecimalField(max_digits=10, decimal_places=2)

    items = CartItemSerializer(many=True)
    coupon = serializers.SerializerMethodField()
    total_price = serializers.SerializerMethodField()

    @extend_schema_field(
        inline_serializer(
            'CartCoupon',
            {'code': serializers.CharField(), 'discount': serializers.IntegerField(help_text='Percentage')},
            allow_null=True,
        )
    )
    def get_coupon(self, obj):
        """
        Get the coupon code and discount applied to the cart.
        """
        coupon = obj.get('coupon')
        return {"code": coupon.code, "discount": coupon.discount} if coupon else None

    @extend_schema_field(
        inline_serializer(
            'CartTotal', {'without_discount': serializers.FloatField(), 'with_discount': serializers.FloatField()}
        )
    )
    def get_total_price(self, obj):
        """
        Calculate the final total price with and without the discount.
        """
        total_price = obj['total_price']
        return {"without_discount": total_price, "with_discount": total_price - obj.get('discount', 0)}


class AddToCartSerializer(serializers.Serializer):
    quantity = serializers.IntegerField(min_value=1, default=1)
    override = serializers.BooleanField(default=False, help_text='Replace the quantity instead of adding to it.')
    variant_id = serializers.UUIDField(
        required=False, allow_null=True, default=None, help_text='Needed for a product with variants.'
    )

    def validate_variant_id(self, value):
        """Return the variant itself, or None."""
        product = self.context['product']
        if value is None:
            if product.has_variants:
                raise serializers.ValidationError('This product has variants. Please choose one.')
            return None
        variant = product.variants.filter(pk=value, active=True).first()
        if variant is None:
            raise serializers.ValidationError('This variant is not available.')
        return variant
