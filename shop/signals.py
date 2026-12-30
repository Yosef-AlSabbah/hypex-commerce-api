from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import ProductVariant


@receiver([post_save, post_delete], sender=ProductVariant)
def update_product_totals(sender, instance, **kwargs):
    """Keep the price and stock of the product right, whoever changes a variant."""
    ProductVariant.update_products([instance.product_id])
