{% extends "base.html" %}
{% block content %}
<h2>Welcome, Dr. {{ user.username }}</h2>
<div class="row mt-4">
  <div class="col-md-6">
    <div class="card shadow text-center p-4">
      <h4>Patient Records</h4>
      <button class="btn btn-outline-primary">View Patients</button>
    </div>
  </div>
  <div class="col-md-6">
    <div class="card shadow text-center p-4">
      <h4>Medicine Stock</h4>
      <button class="btn btn-outline-primary">Check Stock</button>
    </div>
  </div>
</div>
{% endblock %}
