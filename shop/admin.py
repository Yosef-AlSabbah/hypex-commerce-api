from django import forms
from django.contrib import admin
from django.core.exceptions import ValidationError

from .models import Attribute, Category, Product, ProductAttribute, ProductImage, ProductVariant, Review, clean_options


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ('name', 'parent', 'slug')
    list_select_related = ('parent',)
    autocomplete_fields = ('parent',)
    search_fields = ('name',)
    prepopulated_fields = {'slug': ('name',)}


@admin.register(Attribute)
class AttributeAdmin(admin.ModelAdmin):
    list_display = ('name', 'description')
    search_fields = ('name',)


class ProductAttributeInline(admin.TabularInline):
    model = ProductAttribute
    extra = 0
    autocomplete_fields = ('attribute',)


class ProductVariantFormSet(forms.BaseInlineFormSet):
    def clean(self):
        """Compare the variants with each other as they will be, not with the ones in the database."""
        super().clean()
        checked = []
        for form in self.forms:
            variant = form.instance
            if not form.is_valid() or not form.cleaned_data or form in self.deleted_forms:
                continue
            try:
                variant.options = clean_options(variant.options, checked)
            except ValidationError as error:
                form.add_error('options', error.message_dict['options'])
                continue
            checked.append(variant)


class ProductVariantInline(admin.TabularInline):
    model = ProductVariant
    formset = ProductVariantFormSet
    extra = 0
    fields = ('options', 'sku', 'price', 'compare_at_price', 'stock', 'active')


class ProductImageInline(admin.TabularInline):
    model = ProductImage
    extra = 0
    fields = ('image', 'alt_text', 'position')


@admin.register(ProductVariant)
class ProductVariantAdmin(admin.ModelAdmin):
    """Lets the order pages search for variants. They are edited together with their product."""

    search_fields = ('product__name', 'sku')
    list_display = ('product', 'name', 'sku', 'price', 'stock', 'active')
    list_filter = ('active',)
    list_select_related = ('product',)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        # Only with the product. Deleting single variants there goes through the inline.
        return False


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ('name', 'price', 'stock', 'category', 'slug')
    list_filter = ('category', 'tags')
    search_fields = ('name', 'description', 'category__name', 'tags__name')
    prepopulated_fields = {'slug': ('name',)}
    autocomplete_fields = ('category',)
    list_select_related = ('category',)
    inlines = [ProductVariantInline, ProductImageInline, ProductAttributeInline]

    def get_readonly_fields(self, request, obj=None):
        # They follow from the variants.
        return ('price', 'compare_at_price', 'stock') if obj and obj.has_variants else ()

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        # The product was saved with the numbers from before the variants were changed.
        if form.instance.variants.exists():
            ProductVariant.update_products([form.instance.pk])


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ('product', 'user', 'rating', 'created')
    list_filter = ('rating', 'created')
    search_fields = ('product__name', 'user__username', 'comment')
    list_select_related = ('product', 'user')
    autocomplete_fields = ('product', 'user')
