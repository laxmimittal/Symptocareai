-- symptocareai.sql
-- Full schema matching the Flask models and templates (development-safe).
-- WARNING: drops existing tables in symptocareai. BACKUP production data first.

CREATE DATABASE IF NOT EXISTS symptocareai;
USE symptocareai;

-- Drop tables first (development convenience)
SET FOREIGN_KEY_CHECKS = 0;
DROP TABLE IF EXISTS audit_logs;
DROP TABLE IF EXISTS doctor_ratings;
DROP TABLE IF EXISTS prescriptions;
DROP TABLE IF EXISTS appointments;
DROP TABLE IF EXISTS bills;
DROP TABLE IF EXISTS beds;
DROP TABLE IF EXISTS wards;
DROP TABLE IF EXISTS medicines;
DROP TABLE IF EXISTS patients;
DROP TABLE IF EXISTS doctors;
DROP TABLE IF EXISTS users;
SET FOREIGN_KEY_CHECKS = 1;

-- USERS
CREATE TABLE users (
  id INT AUTO_INCREMENT PRIMARY KEY,
  username VARCHAR(80),
  name VARCHAR(150),                     -- templates may expect 'name'
  email VARCHAR(150) UNIQUE NOT NULL,
  password_hash VARCHAR(255) NOT NULL,
  role ENUM('patient','doctor','admin','staff') NOT NULL DEFAULT 'patient',
  phone VARCHAR(30),
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

-- DOCTORS
CREATE TABLE doctors (
  id INT AUTO_INCREMENT PRIMARY KEY,
  user_id INT NOT NULL UNIQUE,
  specialization VARCHAR(100),
  years_experience INT DEFAULT 0,
  rating_avg DECIMAL(3,2) DEFAULT 0,
  rating_count INT DEFAULT 0,
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- PATIENTS
CREATE TABLE patients (
  id INT AUTO_INCREMENT PRIMARY KEY,
  user_id INT NOT NULL UNIQUE,
  dob DATE,
  age INT NULL,
  gender ENUM('male','female','other'),
  address TEXT,
  medical_history TEXT,
  primary_doctor_id INT NULL,
  FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
  FOREIGN KEY (primary_doctor_id) REFERENCES doctors(id) ON DELETE SET NULL
);

-- WARDS
CREATE TABLE wards (
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(100) NOT NULL,
  ward_type ENUM('ICU','Private','General') NOT NULL,
  total_beds INT DEFAULT 0
);

-- BEDS
CREATE TABLE beds (
  id INT AUTO_INCREMENT PRIMARY KEY,
  ward_id INT NOT NULL,
  bed_no VARCHAR(30) NOT NULL,
  status ENUM('available','occupied') DEFAULT 'available',
  patient_id INT NULL,
  FOREIGN KEY (ward_id) REFERENCES wards(id) ON DELETE CASCADE,
  FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE SET NULL
);

-- MEDICINES
CREATE TABLE medicines (
  id INT AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(200) NOT NULL,
  quantity INT DEFAULT 0,
  min_threshold INT DEFAULT 5
);

-- APPOINTMENTS
CREATE TABLE appointments (
  id INT AUTO_INCREMENT PRIMARY KEY,
  patient_id INT NOT NULL,
  doctor_id INT NOT NULL,
  scheduled_at DATETIME NOT NULL,
  status ENUM('pending','scheduled','completed','cancelled') DEFAULT 'pending',
  reason VARCHAR(255),
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
  FOREIGN KEY (doctor_id) REFERENCES doctors(id) ON DELETE CASCADE
);

-- PRESCRIPTIONS
CREATE TABLE prescriptions (
  id INT AUTO_INCREMENT PRIMARY KEY,
  patient_id INT NOT NULL,
  doctor_id INT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  notes TEXT,
  meds_json TEXT,   -- JSON string of meds/quantities
  FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE,
  FOREIGN KEY (doctor_id) REFERENCES doctors(id) ON DELETE SET NULL
);

-- BILLS
CREATE TABLE bills (
  id INT AUTO_INCREMENT PRIMARY KEY,
  patient_id INT NOT NULL,
  amount DECIMAL(10,2) DEFAULT 0,
  status ENUM('paid','unpaid','pending') DEFAULT 'unpaid',
  details TEXT,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE
);

-- DOCTOR RATINGS
CREATE TABLE doctor_ratings (
  id INT AUTO_INCREMENT PRIMARY KEY,
  doctor_id INT NOT NULL,
  patient_id INT NOT NULL,
  rating TINYINT NOT NULL,
  comment TEXT,
  FOREIGN KEY (doctor_id) REFERENCES doctors(id) ON DELETE CASCADE,
  FOREIGN KEY (patient_id) REFERENCES patients(id) ON DELETE CASCADE
);

-- AUDIT LOGS (simple)
CREATE TABLE audit_logs (
  id INT AUTO_INCREMENT PRIMARY KEY,
  actor_user_id INT NULL,
  actor_role VARCHAR(50) NULL,
  action VARCHAR(200) NOT NULL,
  target_table VARCHAR(100) NULL,
  target_id INT NULL,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (actor_user_id) REFERENCES users(id) ON DELETE SET NULL
);

-- SAMPLE DATA (light)
INSERT INTO users (username, name, email, password_hash, role, phone) VALUES
  ('doc1','Dr. Doc1','doc1@mail.com','pbkdf2:sha256:260000$dummy$hash','doctor','+1111111'),
  ('pat1','Patient One','pat1@mail.com','pbkdf2:sha256:260000$dummy$hash','patient','+2222222'),
  ('admin','Admin User','admin@mail.com','pbkdf2:sha256:260000$dummy$hash','admin','+3333333');

-- create doctor/patient records referring to the users above
INSERT INTO doctors (user_id, specialization, years_experience) VALUES
  (1, 'Cardiology', 10);

INSERT INTO patients (user_id, dob, age, gender, address, medical_history, primary_doctor_id) VALUES
  (2, '1995-01-01', 30, 'male', '123 Main St', 'No major history', 1);

-- wards and beds
INSERT INTO wards (name, ward_type, total_beds) VALUES
  ('ICU-1','ICU',2), ('Private-1','Private',2), ('General-1','General',3);

INSERT INTO beds (ward_id, bed_no, status) VALUES
  (1,'ICU-A','available'), (1,'ICU-B','occupied'),
  (2,'P-A','available'), (2,'P-B','available'),
  (3,'G-A','available'), (3,'G-B','occupied'), (3,'G-C','available');

-- medicines
INSERT INTO medicines (name, quantity, min_threshold) VALUES
  ('Paracetamol',50,5), ('Aspirin',3,5), ('Insulin',20,5);

-- appointments sample (use doctor id = 1, patient id = 1)
INSERT INTO appointments (patient_id, doctor_id, scheduled_at, status, reason) VALUES
  (1,1,DATE_ADD(NOW(), INTERVAL 1 DAY),'scheduled','General check');

-- prescriptions sample (meds_json is plain JSON string)
INSERT INTO prescriptions (patient_id, doctor_id, notes, meds_json) VALUES
  (1,1,'Take meds as directed','[{"name":"Paracetamol","qty":2}]');

-- bills
INSERT INTO bills (patient_id, amount, status, details) VALUES
  (1, 150.00, 'unpaid', 'Consultation fee');

-- doctor ratings
INSERT INTO doctor_ratings (doctor_id, patient_id, rating, comment) VALUES
  (1, 1, 5, 'Very professional');

-- quick audit log entry
INSERT INTO audit_logs (actor_user_id, actor_role, action, target_table, target_id) VALUES
  (3, 'admin', 'Initial DB seed', NULL, NULL);

-- done
