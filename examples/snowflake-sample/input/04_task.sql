-- A Snowflake task (a schedule): Fabric has no tasks, a Fabric pipeline does the same
CREATE OR REPLACE TASK ANALYTICS.NIGHTLY_CLOSE
    WAREHOUSE = WISHBRIDGE_WH
    SCHEDULE = 'USING CRON 0 2 * * * Asia/Kolkata'
AS
    CALL ANALYTICS.USP_CLOSEOLDORDERS(30);
