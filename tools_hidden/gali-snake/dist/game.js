const canvas = document.getElementById("gameCanvas");
const ctx = canvas.getContext("2d");

const box = 20;
const canvasSize = 600;
const rows = canvasSize / box;

let direction = "RIGHT";
let snake = [{ x: 5 * box, y: 5 * box }];
let food = spawnFood();
let score = 0;
let gameInterval;
let headImg = null;
let imageReady = false;

document.getElementById("upload").addEventListener("change", function (e) {
  const reader = new FileReader();
  reader.onload = function (event) {
    headImg = new Image();
    headImg.onload = () => {
      imageReady = true;
      startGame();
    };
    headImg.src = event.target.result;
  };
  reader.readAsDataURL(e.target.files[0]);
});

function spawnFood() {
  return {
    x: Math.floor(Math.random() * rows) * box,
    y: Math.floor(Math.random() * rows) * box
  };
}

function draw() {
  ctx.clearRect(0, 0, canvas.width, canvas.height);

  // Draw food
  ctx.fillStyle = "#ff6347";
  ctx.fillRect(food.x, food.y, box, box);

  // Draw snake
  for (let i = 0; i < snake.length; i++) {
    if (i === 0 && imageReady) {
      ctx.drawImage(headImg, snake[i].x, snake[i].y, box, box);
    } else {
      ctx.fillStyle = "#6A5ACD";
      ctx.fillRect(snake[i].x, snake[i].y, box, box);
    }
  }

  // Move
  const head = { x: snake[0].x, y: snake[0].y };

  if (direction === "LEFT") head.x -= box;
  if (direction === "UP") head.y -= box;
  if (direction === "RIGHT") head.x += box;
  if (direction === "DOWN") head.y += box;

  // Collision
  if (
    head.x < 0 || head.y < 0 || 
    head.x >= canvasSize || head.y >= canvasSize ||
    collision(head, snake)
  ) {
    clearInterval(gameInterval);
    document.getElementById("gameOver").style.display = "block";
    return;
  }

  // Eat food
  if (head.x === food.x && head.y === food.y) {
    score++;
    document.getElementById("score").innerText = "Score: " + score;
    food = spawnFood();
  } else {
    snake.pop();
  }

  snake.unshift(head);
}

function collision(head, arr) {
  for (let i = 0; i < arr.length; i++) {
    if (head.x === arr[i].x && head.y === arr[i].y) {
      return true;
    }
  }
  return false;
}

function startGame() {
  document.addEventListener("keydown", setDirection);
  gameInterval = setInterval(draw, 100);
}

function setDirection(event) {
  const key = event.keyCode;
  if (key === 37 && direction !== "RIGHT") direction = "LEFT";
  if (key === 38 && direction !== "DOWN") direction = "UP";
  if (key === 39 && direction !== "LEFT") direction = "RIGHT";
  if (key === 40 && direction !== "UP") direction = "DOWN";
}
