INSERT INTO marketplaces (code, name)
VALUES ('aliexpress', 'AliExpress')
ON CONFLICT (code) DO NOTHING;
