-- A stored procedure: moved by hand (listed as a manual task for the other platforms)
CREATE PROCEDURE dbo.usp_CloseOldOrders @DaysOld INT
AS
BEGIN
    UPDATE dbo.Orders
    SET Status = 'Closed'
    WHERE Status = 'Shipped' AND OrderedAt < DATEADD(day, -@DaysOld, GETDATE());
END;
