-- Reports over the sample warehouse
CREATE VIEW dbo.vw_SalesByCountry AS
SELECT c.Country,
       COUNT(DISTINCT o.OrderId)  AS Orders,
       SUM(oi.Quantity * oi.LinePrice) AS Revenue
FROM dbo.Orders o
JOIN dbo.Customers c ON c.CustomerId = o.CustomerId
JOIN dbo.OrderItems oi ON oi.OrderId = o.OrderId
WHERE o.OrderedAt >= DATEADD(month, -12, GETDATE())
GROUP BY c.Country;

SELECT TOP 10 p.Name, SUM(oi.Quantity) AS Sold
FROM dbo.OrderItems oi
JOIN dbo.Products p ON p.ProductId = oi.ProductId
GROUP BY p.Name
ORDER BY Sold DESC;
