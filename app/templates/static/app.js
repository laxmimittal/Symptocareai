function checkBeds() {
  let beds = Math.floor(Math.random() * 10) + 1;
  document.getElementById("bed-status").innerHTML =
    `<span class="badge bg-success">${beds} Beds Available</span>`;
}
