from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from .models import ProductImage, ProductVariant


@receiver([post_save, post_delete], sender=ProductVariant)
def update_product_totals(sender, instance, **kwargs):
    """Keep the price and stock of the product right, whoever changes a variant."""
    ProductVariant.update_products([instance.product_id])


@receiver(post_delete, sender=ProductImage)
def delete_file(sender, instance, **kwargs):
    """Remove the file too, as soon as it is certain that the row is gone."""
    transaction.on_commit(lambda: instance.image.delete(save=False), robust=True)
