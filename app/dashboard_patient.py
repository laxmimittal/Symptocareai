{% extends "base.html" %}
{% block content %}
<h2>Welcome, {{ user.username }} (Patient)</h2>
<div class="row mt-4">
  <div class="col-md-4">
    <div class="card shadow text-center p-4">
      <h4>Book Doctor</h4>
      <button class="btn btn-outline-primary">Find Doctor</button>
    </div>
  </div>
  <div class="col-md-4">
    <div class="card shadow text-center p-4">
      <h4>Check Bed Availability</h4>
      <button class="btn btn-outline-primary" onclick="checkBeds()">View Beds</button>
      <div id="bed-status" class="mt-2"></div>
    </div>
  </div>
</div>
{% endblock %}
