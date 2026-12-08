-- Run explicitly as the local DBA; does not drop or reset an existing schema.
-- Create a least-privileged application account separately; no credentials in this file.
CREATE DATABASE IF NOT EXISTS staff_lab CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
