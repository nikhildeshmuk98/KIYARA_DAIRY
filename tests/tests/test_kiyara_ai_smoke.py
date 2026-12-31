"""Database-free smoke tests for KIYARA's local AI intent/matching layer."""
from kiyara_ai import detect_intent, detect_category, match_products, build_database_reply

CASES = {
    "hello": "greeting",
    "show my cart": "cart_view",
    "what is in my wishlist": "wishlist_view",
    "show my orders": "orders_view",
    "track my order": "order_track",
    "my subscriptions": "subscriptions_view",
    "current offers": "offers_view",
    "my notifications": "notifications_view",
    "birthday gift status": "birthday_view",
    "my saved addresses": "addresses_view",
    "my profile": "profile_view",
    "add gulab jaumn in my cart": "add_to_cart",
    "add second one": "add_to_cart",
    "price of milk": "price",
    "show me seets": "list",
    "show all products": "list",
    "naaku paalu kavali": "list",
}

for message, expected in CASES.items():
    actual = detect_intent(message)
    assert actual == expected, f"{message!r}: expected {expected}, got {actual}"

catalog = [
    {
        "id": 1, "name": "Gulab Jamun", "category_name": "Sweets",
        "category_slug": "sweets", "price": 80, "stock_quantity": 5,
        "package_quantity": 1, "package_measure": "kg", "package_type": "box",
    },
    {
        "id": 2, "name": "Fresh Milk", "category_name": "Milk",
        "category_slug": "milk", "price": 80, "stock_quantity": 96,
        "package_quantity": 1000, "package_measure": "ml", "package_type": "bottle",
    },
]

assert detect_category("show me seets") == "sweets"
assert [p["name"] for p in match_products("show me seets", catalog, "sweets")] == ["Gulab Jamun"]
assert [p["name"] for p in match_products("add gulab jaumn in my cart", catalog)] == ["Gulab Jamun"]
assert "Rs. 80.00" in build_database_reply("price of gulab jamun", catalog)
assert "Rs. 80.00" in build_database_reply("what is its price", catalog, context_products=[catalog[0]])
assert "Add to cart" in build_database_reply("add second one", catalog, context_products=[catalog[0]])

print(f"PASS: {len(CASES)} intent tests and product/context smoke tests")
