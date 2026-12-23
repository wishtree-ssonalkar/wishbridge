-- Sample warehouse (Microsoft Fabric / T-SQL)
CREATE TABLE dbo.Customers (
    CustomerId   INT          NOT NULL,
    FullName     VARCHAR(100) NOT NULL,
    Email        VARCHAR(150) NULL,
    Country      VARCHAR(40)  NULL,
    IsActive     BIT          NOT NULL,
    JoinedOn     DATE         NOT NULL
);

CREATE TABLE dbo.Products (
    ProductId    INT           NOT NULL,
    Name         VARCHAR(120)  NOT NULL,
    Category     VARCHAR(40)   NULL,
    UnitPrice    DECIMAL(10,2) NOT NULL
);

CREATE TABLE dbo.Orders (
    OrderId      INT          NOT NULL,
    CustomerId   INT          NOT NULL,
    OrderedAt    DATETIME2(6) NOT NULL,
    Status       VARCHAR(20)  NOT NULL,
    Total        DECIMAL(12,2) NULL
);

CREATE TABLE dbo.OrderItems (
    OrderId      INT           NOT NULL,
    LineNo       INT           NOT NULL,
    ProductId    INT           NOT NULL,
    Quantity     INT           NOT NULL,
    LinePrice    DECIMAL(12,2) NOT NULL
);

CREATE TABLE dbo.Payments (
    PaymentId    INT           NOT NULL,
    OrderId      INT           NOT NULL,
    PaidAt       DATETIME2(6)  NULL,
    Amount       DECIMAL(12,2) NOT NULL,
    Method       VARCHAR(20)   NULL
);
