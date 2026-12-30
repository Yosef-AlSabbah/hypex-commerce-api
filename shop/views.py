from django.db import transaction
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import (
    OpenApiExample,
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    extend_schema_view,
)
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.filters import OrderingFilter
from rest_framework.permissions import IsAuthenticated, IsAuthenticatedOrReadOnly
from rest_framework.response import Response
from rest_framework.views import APIView

from cart.cart import Cart
from ecommerce_api.core.mixins import PaginationMixin
from ecommerce_api.core.permissions import IsOwnerOrStaff
from orders.models import Order
from shop.filters import InStockFilterBackend, ProductFilter, ProductSearchFilterBackend

from .models import Category, Product, ProductImage, ProductVariant, Review, WishlistItem
from .recommender import Recommender
from .serializers import (
    CategorySerializer,
    CategoryTreeSerializer,
    ProductDetailSerializer,
    ProductImageSerializer,
    ProductSerializer,
    ProductVariantSerializer,
    ReviewSerializer,
    WishlistItemSerializer,
)


@extend_schema(parameters=[OpenApiParameter('product_slug', str, OpenApiParameter.PATH)])
@extend_schema_view(
    retrieve=extend_schema(
        operation_id="review_retrieve",
        description="Retrieve a specific review by ID.",
        tags=["Reviews"],
        responses={
            200: OpenApiResponse(ReviewSerializer, description="Review retrieved successfully."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Permission denied."),
            404: OpenApiResponse(description="Review not found."),
        },
    ),
    list=extend_schema(
        operation_id="review_list",
        description="List all reviews for a product.",
        tags=["Reviews"],
        responses={200: OpenApiResponse(ReviewSerializer, description="Reviews retrieved successfully.")},
    ),
    create=extend_schema(
        operation_id="review_create",
        description="Create a new review for a product. Requires authentication.",
        tags=["Reviews"],
        responses={
            201: OpenApiResponse(ReviewSerializer, description="Review created successfully."),
            400: OpenApiResponse(description="Invalid input data."),
            403: OpenApiResponse(description="Only customers who bought the product can review it."),
            401: OpenApiResponse(description="Authentication required."),
        },
    ),
    update=extend_schema(
        operation_id="review_update",
        description="Update an existing review. Only the review owner can update.",
        tags=["Reviews"],
        responses={
            200: OpenApiResponse(ReviewSerializer, description="Review updated successfully."),
            400: OpenApiResponse(description="Invalid input data."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Permission denied."),
            404: OpenApiResponse(description="Review not found."),
        },
    ),
    partial_update=extend_schema(
        operation_id="review_partial_update",
        description="Partially update an existing review. Only the review owner can update.",
        tags=["Reviews"],
        responses={
            200: OpenApiResponse(ReviewSerializer, description="Review updated successfully."),
            400: OpenApiResponse(description="Invalid input data."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Permission denied."),
            404: OpenApiResponse(description="Review not found."),
        },
    ),
    destroy=extend_schema(
        operation_id="review_destroy",
        description="Delete a review. Only the review owner can delete.",
        tags=["Reviews"],
        responses={
            204: OpenApiResponse(description="Review deleted successfully."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Permission denied."),
            404: OpenApiResponse(description="Review not found."),
        },
    ),
)
class ReviewViewSet(viewsets.ModelViewSet):
    """
    API endpoint for creating, updating, deleting, and listing reviews for a specific product.
    Only authenticated users can create reviews. Only the review owner or a staff member can delete reviews.
    Only the review owner can update reviews. Users can only leave one review per product, and only for
    products they have purchased.
    """

    serializer_class = ReviewSerializer
    permission_classes = [IsAuthenticatedOrReadOnly]

    def get_permissions(self):
        if self.action in ['update', 'partial_update', 'destroy']:
            self.permission_classes = [IsOwnerOrStaff]
        return super().get_permissions()

    def get_queryset(self):
        return Review.objects.filter(product__slug=self.kwargs.get('product_slug')).select_related('user')

    def perform_create(self, serializer):
        product = get_object_or_404(Product, slug=self.kwargs['product_slug'])
        user = self.request.user
        if not product.order_items.filter(order__user=user, order__status__in=Order.PAID_STATUSES).exists():
            raise PermissionDenied("You can only review products you have purchased and paid for.")
        if product.reviews.filter(user=user).exists():
            raise ValidationError("You have already reviewed this product. You can edit your review.")
        serializer.save(product=product, user=user)


@extend_schema_view(
    list=extend_schema(
        operation_id="product_list",
        description="List all products with filtering, ordering, and search. Sold-out products are left out.",
        tags=["Products"],
        parameters=[
            OpenApiParameter(name="tag", description="Filter products by tag slug", required=False, type=str),
            OpenApiParameter(
                name="category",
                description="Filter products by category slug. Includes the categories below it.",
                required=False,
                type=str,
            ),
        ],
    ),
    retrieve=extend_schema(
        operation_id="product_retrieve",
        description="Retrieve a single product by slug.",
        tags=["Products"],
        responses={
            200: OpenApiResponse(ProductDetailSerializer, description="Product details retrieved successfully."),
            404: OpenApiResponse(description="Product not found."),
        },
    ),
    create=extend_schema(
        operation_id="product_create",
        description="Create a new product. Requires authentication and ownership/staff status.",
        tags=["Products"],
        responses={
            201: OpenApiResponse(ProductSerializer, description="Product created successfully."),
            400: OpenApiResponse(description="Invalid input data."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Permission denied - must be owner or staff."),
        },
    ),
    update=extend_schema(
        operation_id="product_update",
        description="Update an existing product. Requires ownership or staff status.",
        tags=["Products"],
        responses={
            200: OpenApiResponse(ProductSerializer, description="Product updated successfully."),
            400: OpenApiResponse(description="Invalid input data."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Permission denied - must be owner or staff."),
            404: OpenApiResponse(description="Product not found."),
        },
    ),
    partial_update=extend_schema(
        operation_id="product_partial_update",
        description="Partially update an existing product. Requires ownership or staff status.",
        tags=["Products"],
        responses={
            200: OpenApiResponse(ProductSerializer, description="Product updated successfully."),
            400: OpenApiResponse(description="Invalid input data."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Permission denied - must be owner or staff."),
            404: OpenApiResponse(description="Product not found."),
        },
    ),
    destroy=extend_schema(
        operation_id="product_destroy",
        description="Delete a product. Requires ownership or staff status.",
        tags=["Products"],
        responses={
            204: OpenApiResponse(description="Product deleted successfully."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Permission denied - must be owner or staff."),
            404: OpenApiResponse(description="Product not found."),
        },
    ),
    list_user_products=extend_schema(
        operation_id="product_list_user",
        description="List products belonging to the authenticated user or a specified user by username.",
        tags=["Products"],
        parameters=[
            OpenApiParameter(
                name="username",
                description="Filter products by the username of the user. Optional.",
                required=False,
                type=str,
            ),
        ],
        responses={
            200: OpenApiResponse(ProductSerializer(many=True), description="User products retrieved successfully."),
            401: OpenApiResponse(description="Authentication required."),
        },
    ),
)
class ProductViewSet(PaginationMixin, viewsets.ModelViewSet):
    """
    API endpoint for managing products.
    Supports listing, retrieving, creating, updating, and deleting products.
    Includes filtering, ordering, and recommendations.
    """

    queryset = Product.objects.with_details()
    permission_classes = [permissions.IsAuthenticatedOrReadOnly, IsOwnerOrStaff]
    serializer_class = ProductSerializer
    filterset_class = ProductFilter
    # Ordering comes last: it replaces the order by relevance only if the client asks for one.
    filter_backends = [
        DjangoFilterBackend,
        InStockFilterBackend,
        ProductSearchFilterBackend,
        OrderingFilter,
    ]
    ordering_fields = ['name', 'price', 'stock', 'created']
    lookup_field = 'slug'

    def get_permissions(self):
        if self.action in ['list_user_products']:
            self.permission_classes = [permissions.AllowAny]
        return super().get_permissions()

    def get_serializer_class(self):
        if self.action == 'retrieve':
            return ProductDetailSerializer
        return super().get_serializer_class()

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)

    @extend_schema(
        operation_id='product_recommendations',
        description='Up to 10 products for this visitor, based on earlier orders, the wishlist and the cart.',
        tags=['Products'],
        filters=False,
        responses=ProductSerializer(many=True),
    )
    @action(detail=False, methods=['get'], pagination_class=None, permission_classes=[permissions.AllowAny])
    def recommendations(self, request):
        products = Recommender().suggest_for_user(request.user, cart_product_ids=Cart(request).product_ids)
        return Response(self.get_serializer(products, many=True).data)

    @action(detail=False, methods=['get'], url_path='user-products', url_name='user-products')
    def list_user_products(self, request):
        """Products of one seller, including those that are sold out."""
        username = request.query_params.get('username')
        if username:
            queryset = self.get_queryset().filter(user__username=username)
        elif request.user.is_authenticated:
            queryset = self.get_queryset().filter(user=request.user)
        else:
            return Response({"detail": "Authentication required to view your products."}, status=401)
        page = self.paginate_queryset(queryset)
        return self.get_paginated_response(self.get_serializer(page, many=True).data)


class ProductPartViewSet(viewsets.ModelViewSet):
    """What belongs to one product: everybody can read it, and its seller and staff can change it."""

    permission_classes = [IsAuthenticatedOrReadOnly]
    pagination_class = None

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        products = Product.objects.all()
        if request.method not in permissions.SAFE_METHODS:
            # Orders lock the product too, so stock, prices and options do not change in the meantime.
            products = products.select_for_update()
        self.product = get_object_or_404(products, slug=kwargs['product_slug'])
        self.is_seller = request.user.is_staff or self.product.user_id == request.user.pk
        if request.method not in permissions.SAFE_METHODS and not self.is_seller:
            raise PermissionDenied()

    @transaction.atomic
    def dispatch(self, request, *args, **kwargs):
        response = super().dispatch(request, *args, **kwargs)
        if response.status_code >= 400:
            transaction.set_rollback(True)
        return response

    def perform_create(self, serializer):
        serializer.save(product=self.product)

    def get_serializer_context(self):
        return {**super().get_serializer_context(), 'product': getattr(self, 'product', None)}


IMAGE_NOT_FOUND = OpenApiResponse(description='There is no such product or picture.')
IMAGE_ERRORS = {
    400: OpenApiResponse(description='Not a picture, too big, or too many of them.'),
    401: OpenApiResponse(description='Authentication required.'),
    403: OpenApiResponse(description='Only the seller of the product and staff can do this.'),
    404: IMAGE_NOT_FOUND,
}
VARIANT_NOT_FOUND = OpenApiResponse(description='There is no such product or variant.')
VARIANT_ERRORS = {
    400: OpenApiResponse(description='Invalid or duplicate options, or a duplicate SKU.'),
    401: OpenApiResponse(description='Authentication required.'),
    403: OpenApiResponse(description='Only the seller of the product and staff can do this.'),
    404: VARIANT_NOT_FOUND,
}


@extend_schema(tags=['Variants'], parameters=[OpenApiParameter('product_slug', str, OpenApiParameter.PATH)])
@extend_schema_view(
    list=extend_schema(
        operation_id='variant_list',
        summary='List the variants of a product',
        description='Everybody sees the active variants. The seller of the product and staff see all of them.',
        responses={200: ProductVariantSerializer(many=True), 404: VARIANT_NOT_FOUND},
    ),
    retrieve=extend_schema(
        operation_id='variant_retrieve',
        summary='Get a variant',
        responses={200: ProductVariantSerializer, 404: VARIANT_NOT_FOUND},
    ),
    create=extend_schema(
        operation_id='variant_create',
        summary='Add a variant',
        description='The first variant replaces the price and stock of the product itself. From then on customers '
        'have to choose a variant.',
        responses={201: ProductVariantSerializer, **VARIANT_ERRORS},
        examples=[
            OpenApiExample(
                'A red shirt in size M',
                value={'options': {'Color': 'Red', 'Size': 'M'}, 'sku': 'SHIRT-RED-M', 'price': '24.99', 'stock': 40},
                request_only=True,
            )
        ],
    ),
    update=extend_schema(
        operation_id='variant_update',
        summary='Replace a variant',
        responses={200: ProductVariantSerializer, **VARIANT_ERRORS},
    ),
    partial_update=extend_schema(
        operation_id='variant_partial_update',
        summary='Change a variant',
        description='For example its price or stock.',
        responses={200: ProductVariantSerializer, **VARIANT_ERRORS},
    ),
    destroy=extend_schema(
        operation_id='variant_destroy',
        summary='Delete a variant',
        description='A variant that was already ordered is only deactivated, so that canceled orders can return '
        'their items to its stock.',
        responses={
            204: OpenApiResponse(description='The variant is no longer sold.'),
            401: VARIANT_ERRORS[401],
            403: VARIANT_ERRORS[403],
            404: VARIANT_NOT_FOUND,
        },
    ),
)
class ProductVariantViewSet(ProductPartViewSet):
    """The versions of a product that are sold separately, for example sizes and colours."""

    queryset = ProductVariant.objects.none()
    serializer_class = ProductVariantSerializer
    lookup_url_kwarg = 'variant_id'
    lookup_value_converter = 'uuid'

    def get_queryset(self):
        variants = self.product.variants.all()
        return variants if self.is_seller else variants.filter(active=True)

    def perform_destroy(self, variant):
        if variant.order_items.exists():
            variant.active = False
            variant.save()
        else:
            variant.delete()


@extend_schema(tags=['Images'], parameters=[OpenApiParameter('product_slug', str, OpenApiParameter.PATH)])
@extend_schema_view(
    list=extend_schema(
        operation_id='image_list',
        description='The pictures of a product, in the order in which they are shown.',
        responses={200: ProductImageSerializer(many=True), 404: IMAGE_NOT_FOUND},
    ),
    retrieve=extend_schema(
        operation_id='image_retrieve',
        description='One picture of a product.',
        responses={200: ProductImageSerializer, 404: IMAGE_NOT_FOUND},
    ),
    create=extend_schema(
        operation_id='image_create',
        summary='Upload a picture',
        description='Up to 10 pictures for a product, with up to 5 MB each. Send the file as `multipart/form-data`.',
        request={'multipart/form-data': ProductImageSerializer},
        responses={201: ProductImageSerializer, **IMAGE_ERRORS},
    ),
    update=extend_schema(
        operation_id='image_update',
        description='Replace a picture and its description.',
        request={'multipart/form-data': ProductImageSerializer},
        responses={200: ProductImageSerializer, **IMAGE_ERRORS},
    ),
    partial_update=extend_schema(
        operation_id='image_partial_update',
        description='Change the text, position or variant of a picture.',
        responses={200: ProductImageSerializer, **IMAGE_ERRORS},
    ),
    destroy=extend_schema(
        operation_id='image_destroy',
        description='Delete a picture together with its file.',
        responses={
            204: OpenApiResponse(description='The picture is deleted.'),
            401: IMAGE_ERRORS[401],
            403: IMAGE_ERRORS[403],
            404: IMAGE_NOT_FOUND,
        },
    ),
)
class ProductImageViewSet(ProductPartViewSet):
    """The gallery of a product."""

    queryset = ProductImage.objects.none()
    serializer_class = ProductImageSerializer
    lookup_url_kwarg = 'image_id'
    lookup_value_converter = 'int'

    def get_queryset(self):
        return self.product.images.all()

    def perform_update(self, serializer):
        image = serializer.instance.image
        old = image.name
        serializer.save()
        if serializer.instance.image.name != old:
            storage = image.storage
            transaction.on_commit(lambda: storage.delete(old), robust=True)


@extend_schema_view(
    list=extend_schema(
        operation_id="category_list",
        description="List all product categories. Publicly accessible.",
        tags=["Categories"],
        responses={
            200: OpenApiResponse(CategorySerializer, description="Categories retrieved successfully."),
        },
    ),
    retrieve=extend_schema(
        operation_id="category_retrieve",
        description="Retrieve a single category by slug.",
        tags=["Categories"],
        responses={
            200: OpenApiResponse(CategorySerializer, description="Category details retrieved successfully."),
            404: OpenApiResponse(description="Category not found."),
        },
    ),
    create=extend_schema(
        operation_id="category_create",
        description="Create a new category. Requires admin privileges.",
        tags=["Categories"],
        responses={
            201: OpenApiResponse(CategorySerializer, description="Category created successfully."),
            400: OpenApiResponse(description="Invalid input data."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Admin privileges required."),
        },
    ),
    update=extend_schema(
        operation_id="category_update",
        description="Update an existing category. Requires admin privileges.",
        tags=["Categories"],
        responses={
            200: OpenApiResponse(CategorySerializer, description="Category updated successfully."),
            400: OpenApiResponse(description="Invalid input data."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Admin privileges required."),
            404: OpenApiResponse(description="Category not found."),
        },
    ),
    partial_update=extend_schema(
        operation_id="category_partial_update",
        description="Partially update an existing category. Requires admin privileges.",
        tags=["Categories"],
        responses={
            200: OpenApiResponse(CategorySerializer, description="Category updated successfully."),
            400: OpenApiResponse(description="Invalid input data."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Admin privileges required."),
            404: OpenApiResponse(description="Category not found."),
        },
    ),
    destroy=extend_schema(
        operation_id="category_destroy",
        description="Delete a category. Requires admin privileges.",
        tags=["Categories"],
        responses={
            204: OpenApiResponse(description="Category deleted successfully."),
            401: OpenApiResponse(description="Authentication required."),
            403: OpenApiResponse(description="Admin privileges required."),
            404: OpenApiResponse(description="Category not found."),
        },
    ),
)
class CategoryViewSet(PaginationMixin, viewsets.ModelViewSet):
    """
    API endpoint for managing product categories.
    Allows listing and retrieving categories for all users.
    Creation, update, and deletion require admin privileges.
    """

    queryset = Category.objects.select_related('parent').prefetch_related('attributes')
    permission_classes = [permissions.AllowAny]
    serializer_class = CategorySerializer
    lookup_field = 'slug'

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            self.permission_classes = [permissions.AllowAny]
        else:
            self.permission_classes = [permissions.IsAdminUser]
        return super().get_permissions()


class CategoryTreeAPIView(APIView):
    permission_classes = [permissions.AllowAny]

    @extend_schema(
        operation_id='category_tree',
        description='All categories at once, each with the ones below it. For menus.',
        tags=['Categories'],
        responses=CategoryTreeSerializer(many=True),
    )
    def get(self, request):
        nodes, parents = {}, {}
        for pk, name, slug, parent in Category.objects.values_list('pk', 'name', 'slug', 'parent'):
            nodes[pk] = {'name': name, 'slug': slug, 'children': []}
            parents[pk] = parent
        for pk, parent in parents.items():
            if parent:
                nodes[parent]['children'].append(nodes[pk])
        return Response([node for pk, node in nodes.items() if not parents[pk]])


@extend_schema_view(
    list=extend_schema(description='The saved products of the current user, the newest first.', tags=['Wishlist']),
    create=extend_schema(
        description='Save a product. Saving it again changes nothing.',
        tags=['Wishlist'],
        responses={
            201: WishlistItemSerializer,
            200: OpenApiResponse(WishlistItemSerializer, description='The product was already saved.'),
        },
    ),
    destroy=extend_schema(description='Remove a product from the wishlist.', tags=['Wishlist']),
)
class WishlistViewSet(
    PaginationMixin, mixins.ListModelMixin, mixins.CreateModelMixin, mixins.DestroyModelMixin, viewsets.GenericViewSet
):
    queryset = WishlistItem.objects.none()
    serializer_class = WishlistItemSerializer
    permission_classes = [IsAuthenticated]
    lookup_field = 'product'
    lookup_url_kwarg = 'product_id'
    lookup_value_converter = 'uuid'

    def get_queryset(self):
        return WishlistItem.objects.filter(user=self.request.user).prefetch_related(
            Prefetch('product', Product.objects.with_details())
        )

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        product = serializer.validated_data['product']
        _, created = WishlistItem.objects.get_or_create(user=request.user, product=product)
        item = self.get_queryset().get(product=product)
        return Response(
            self.get_serializer(item).data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK
        )
