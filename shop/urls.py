from django.urls import path
from rest_framework.routers import DefaultRouter
from rest_framework_nested import routers

from .views import (
    CategoryTreeAPIView,
    CategoryViewSet,
    ProductImageViewSet,
    ProductVariantViewSet,
    ProductViewSet,
    ReviewViewSet,
)

router = DefaultRouter()
router.register('products', ProductViewSet, basename='product')
router.register('categories', CategoryViewSet, basename='category')

# Create a nested router for products/reviews
products_router = routers.NestedDefaultRouter(router, r'products', lookup='product')
products_router.register(r'reviews', ReviewViewSet, basename='product-reviews')
products_router.register(r'variants', ProductVariantViewSet, basename='product-variants')
products_router.register(r'images', ProductImageViewSet, basename='product-images')

urlpatterns = [path('category-tree/', CategoryTreeAPIView.as_view(), name='category-tree')]
urlpatterns += router.urls
urlpatterns += products_router.urls
