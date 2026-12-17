-- Sample data for PostgreSQL (tests and new installs). Safe to re-run. Replace with your real data.
INSERT INTO categories VALUES (1,'Furniture',NULL),(2,'Office chairs',1),(3,'Lighting',NULL) ON CONFLICT DO NOTHING;
INSERT INTO suppliers (id,name,email,phone,country) VALUES
 (1,'Acme Supplies','orders@acme.example','+91-44-4000-0001','IN'),
 (2,'Bright Lights Ltd','sales@bright.example','+44-20-7000-0002','GB') ON CONFLICT DO NOTHING;
INSERT INTO warehouses VALUES (1,'CHN-1','Chennai Main','Chennai'),(2,'BLR-1','Bengaluru North','Bengaluru') ON CONFLICT DO NOTHING;
INSERT INTO products VALUES
 (1,'DESK-1','Standing desk',1,1,250,140,1),
 (2,'CHAIR-1','Ergo chair',2,1,120,60,1),
 (3,'LAMP-1','Desk lamp',3,2,40,15,1),
 (4,'LAMP-2','Floor lamp',3,2,90,40,1),
 (5,'SHELF-1','Bookshelf',1,1,180,95,1) ON CONFLICT DO NOTHING;
INSERT INTO inventory VALUES
 (1,1,1,12,5),(2,2,1,3,10),(3,3,1,40,10),(4,3,2,25,10),(5,4,2,8,4),(6,5,1,0,2) ON CONFLICT DO NOTHING;
INSERT INTO employees VALUES
 (1,'Maria Lopez','maria@company.example','finance',1),
 (2,'Ravi Kumar','ravi@company.example','support',1),
 (3,'Lena Fischer','lena@company.example','warehouse',1) ON CONFLICT DO NOTHING;
INSERT INTO customers (id,name,email,phone) VALUES
 (101,'Asha Rao','asha@example.com','+91-98400-11111'),
 (102,'Ben Ortiz','ben@example.com','+1-415-555-0102'),
 (103,'Chen Wei','chen@example.com','+65-8123-0103') ON CONFLICT DO NOTHING;
INSERT INTO addresses VALUES
 (1,101,'shipping','12 Beach Rd','Chennai','600001','IN'),
 (2,102,'shipping','500 Market St','San Francisco','94105','US'),
 (3,103,'shipping','8 Orchard Ln','Singapore','238800','SG') ON CONFLICT DO NOTHING;
INSERT INTO coupons VALUES (1,'WELCOME10',10,'2027-12-31',1) ON CONFLICT DO NOTHING;
INSERT INTO orders (id,customer_id,shipping_address_id,coupon_id,status,total) VALUES
 (1,101,1,NULL,'shipped',250),
 (2,102,2,NULL,'paid',120),
 (3,101,1,1,'paid',36),
 (4,103,3,NULL,'pending',90) ON CONFLICT DO NOTHING;
INSERT INTO order_items VALUES (1,1,1,1,250),(2,2,2,1,120),(3,3,3,1,40),(4,4,4,1,90) ON CONFLICT DO NOTHING;
INSERT INTO payment_gateways VALUES (1,'paygate','PayGate'),(2,'otherpay','OtherPay') ON CONFLICT DO NOTHING;
INSERT INTO payments (id,order_id,gateway_id,amount,currency,card_brand,card_last4,gateway_txn_id,status) VALUES
 (1,1,1,250,'INR','visa','1111','pg_txn_0001','captured'),
 (2,2,2,120,'USD','mastercard','0004','op_txn_0002','captured'),
 (3,3,1,36,'INR','visa','1111','pg_txn_0003','captured'),
 (4,4,1,90,'SGD','amex','0005','pg_txn_0004','pending') ON CONFLICT DO NOTHING;
INSERT INTO invoices (id,order_id,number,amount,tax,status) VALUES
 (1,1,'INV-2026-0001',250,45,'paid'),(2,2,'INV-2026-0002',120,0,'paid'),(3,3,'INV-2026-0003',36,6.48,'paid') ON CONFLICT DO NOTHING;
INSERT INTO shipments VALUES
 (1,1,1,'BlueDart','BD123456789IN','in_transit','2026-12-08',NULL) ON CONFLICT DO NOTHING;
INSERT INTO purchase_orders (id,supplier_id,warehouse_id,status,created_by) VALUES (1,1,1,'submitted','staff-agent') ON CONFLICT DO NOTHING;
INSERT INTO purchase_order_items VALUES (1,1,2,20,60) ON CONFLICT DO NOTHING;
INSERT INTO support_tickets (id,customer_id,order_id,assigned_to,subject,body,status,priority) VALUES
 (1,101,1,2,'Where is my desk?','Order 1 has not arrived yet.','open','normal'),
 (2,102,2,2,'Chair squeaks','The chair makes noise.','pending','low') ON CONFLICT DO NOTHING;