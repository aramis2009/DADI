# Mapping of 127.0.0.1:8765 (decided by: baseline)

22 requests in the HAR, 20 after universal rules, 5 critical.
Dropped by universal rules: {'static': 2}

Login: POST `http://127.0.0.1:8765/api/auth/login` (page http://127.0.0.1:8765/); fields: user=secret, pass=secret

## navigation to /  (`127_0_0_1_8765__read_i18n`, verb: read, usage 25.0%)
- #3 **GET** `http://127.0.0.1:8765/api/i18n` business_read/read p=0.7
  - parameters: lang; other fields: -

## search product  (`127_0_0_1_8765__read_products`, verb: read, usage 25.0%)
- #11 **GET** `http://127.0.0.1:8765/api/products` business_read/read p=0.7
  - parameters: q; other fields: {'session': 1}

## create order  (`127_0_0_1_8765__create_orders`, verb: create, usage 25.0%)
- #15 **POST** `http://127.0.0.1:8765/api/orders` business_write/create p=0.85
  - parameters: sku, qty; other fields: {'session': 2}

## cancel order  (`127_0_0_1_8765__delete_orders`, verb: delete, usage 25.0%)
- #19 **DELETE** `http://127.0.0.1:8765/api/orders/{id}` business_write/delete p=0.85
  - parameters: order_id; other fields: {'session': 2}

## log in  (`127_0_0_1_8765__auth_auth_login`, verb: auth, usage 0%)
- #7 **POST** `http://127.0.0.1:8765/api/auth/login` auth/auth p=1.0
  - parameters: -; other fields: {'secret': 2}; opens first http://127.0.0.1:8765/
