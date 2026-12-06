# Mapping of 127.0.0.1:8770 (decided by: baseline)

40 requests in the HAR, 16 after universal rules, 8 critical.
Dropped by universal rules: {'static': 24}

Login: POST `http://127.0.0.1:8770/login.php` (page http://127.0.0.1:8770/); fields: usuario=secret, clave=secret

## intent: form "Buscar" GET /buscar.php  (`127_0_0_1_8770__read_buscar`, verb: read, usage 50.0%)
- #19 **GET** `http://127.0.0.1:8770/buscar.php` business_read/read p=0.7
  - parameters: q; other fields: -

## intent: view /cliente.php?id={…}  (`127_0_0_1_8770__read_saldo`, verb: read, usage 50.0%)
- #28 **GET** `http://127.0.0.1:8770/cliente.php` business_read/read p=0.7
  - parameters: id; other fields: -
- #31 **GET** `http://127.0.0.1:8770/api/saldo.php` business_read/read p=0.7
  - parameters: id; other fields: -
- #32 **GET** `http://127.0.0.1:8770/cliente.php` business_read/read p=0.7
  - parameters: id; other fields: -
- #35 **GET** `http://127.0.0.1:8770/api/saldo.php` business_read/read p=0.7
  - parameters: id; other fields: -
- #36 **GET** `http://127.0.0.1:8770/cliente.php` business_read/read p=0.7
  - parameters: id; other fields: -
- #39 **GET** `http://127.0.0.1:8770/api/saldo.php` business_read/read p=0.7
  - parameters: id; other fields: -

## log in  (`127_0_0_1_8770__auth_login`, verb: auth, usage 0%)
- #3 **POST** `http://127.0.0.1:8770/login.php` auth/auth p=1.0
  - parameters: -; other fields: {'secret': 2}; opens first http://127.0.0.1:8770/

## Write forms detected but not submitted (safe mode)
- **POST** `http://127.0.0.1:8770/guardar_pedido.php` on "Nuevo pedido" button ['Crear pedido'] fields: cliente_id, producto, cantidad (`127_0_0_1_8770__write_guardar_pedido`)
- **POST** `http://127.0.0.1:8770/guardar_cliente.php` on "Cliente ACME LTDA" button ['Guardar cambios'] fields: telefono (`127_0_0_1_8770__write_guardar_cliente`)
