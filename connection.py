import os
import logging
from aiogram import Bot, Dispatcher, types, executor
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.utils.exceptions import MessageNotModified
from dotenv import load_dotenv
from aiogram.dispatcher import FSMContext
from aiogram.dispatcher.filters.state import State, StatesGroup
from aiogram.contrib.fsm_storage.memory import MemoryStorage
import aiosqlite
import asyncio
async def keep_alive():
    while True:
        await asyncio.sleep(60)  # Ping every 60 seconds

async def main():
    await asyncio.gather(
        keep_alive(),
    )

# Start keep_alive in background when bot starts
async def on_startup(dp):
    await init_db()
    asyncio.create_task(keep_alive())
    logging.info("Bot started successfully.")
load_dotenv()
logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("❌ BOT_TOKEN missing! Please set it in your .env")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(bot, storage=MemoryStorage())

DB_FILE = "bot_database.db"

# --- Async DB helpers ---

async def init_db():
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id TEXT PRIMARY KEY,
            pts INTEGER DEFAULT 0,
            invited_by TEXT,
            ref_processed INTEGER DEFAULT 0,
            banned INTEGER DEFAULT 0
        )
        """)
        await db.execute("""
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL
        )
        """)
        await db.execute("""
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            cat_id INTEGER,
            name TEXT,
            cost INTEGER,
            login TEXT,
            password TEXT,
            stock INTEGER DEFAULT 1,
            FOREIGN KEY(cat_id) REFERENCES categories(id)
        )
        """)
        await db.commit()
    logging.info("✅ DB initialized")

# User helpers
async def get_user(user_id: str):
    async with aiosqlite.connect(DB_FILE) as db:
        async with db.execute("SELECT user_id, pts, invited_by, ref_processed, banned FROM users WHERE user_id=?", (user_id,)) as cursor:
            return await cursor.fetchone()

async def add_user(user_id: str, invited_by: str = None):
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("INSERT OR IGNORE INTO users (user_id, invited_by) VALUES (?, ?)", (user_id, invited_by))
        await db.commit()

async def update_user_points(user_id: str, points_change: int):
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("UPDATE users SET pts = pts + ? WHERE user_id=?", (points_change, user_id))
        await db.commit()

async def mark_ref_processed(user_id: str):
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("UPDATE users SET ref_processed = 1 WHERE user_id=?", (user_id,))
        await db.commit()

async def get_points(user_id: str) -> int:
    async with aiosqlite.connect(DB_FILE) as db:
        async with db.execute("SELECT pts FROM users WHERE user_id=?", (user_id,)) as cursor:
            res = await cursor.fetchone()
            return res[0] if res else 0

async def user_banned(user_id: str) -> bool:
    async with aiosqlite.connect(DB_FILE) as db:
        async with db.execute("SELECT banned FROM users WHERE user_id=?", (user_id,)) as cursor:
            res = await cursor.fetchone()
            return res[0] == 1 if res else False

# Admins and channels
ADMIN_IDS = {"7530185414", "6220764008"}
REQUIRED_CHANNELS = ["@Volpepublicstock", "@Volpechat"]

# --- Helper to check channel membership ---
async def is_member(user_id: int, channel: str) -> bool:
    try:
        member = await bot.get_chat_member(chat_id=channel, user_id=user_id)
        return member.status in ["member", "creator", "administrator"]
    except Exception as e:
        logging.warning(f"Cannot check membership for user {user_id} in {channel}: {e}")
        return False

async def check_channels(user_id: int) -> bool:
    for ch in REQUIRED_CHANNELS:
        if not await is_member(user_id, ch):
            return False
    return True

def is_admin(user_id: int) -> bool:
    return str(user_id) in ADMIN_IDS

# --- FSM States ---
class AddAccountStates(StatesGroup):
    category = State()
    name = State()
    cost = State()
    login = State()
    password = State()
    stock = State()

class AddCategoryStates(StatesGroup):
    name = State()

class AdminActions(StatesGroup):
    reset_user_id = State()
    ban_user_id = State()
    delete_product_name = State()
    delete_category_name = State()

# --- Keyboards ---

def main_menu(admin_button=False):
    kb = InlineKeyboardMarkup(row_width=2)
    kb.add(
        InlineKeyboardButton("🏪 Shop", callback_data="shop"),
        InlineKeyboardButton("📊 My Points", callback_data="points"),
        InlineKeyboardButton("🎁 Invite Friends", callback_data="invite"),
        InlineKeyboardButton("❓ Help", callback_data="help"),
    )
    if admin_button:
        kb.add(InlineKeyboardButton("⚙️ Admin Features", callback_data="admin_features"))
    return kb

def admin_menu():
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(
        InlineKeyboardButton("➕ Add Category", callback_data="add_category"),
        InlineKeyboardButton("➕ Add Account", callback_data="add_account"),
        InlineKeyboardButton("🗑️ Delete Account", callback_data="delete_account"),
        InlineKeyboardButton("🗑️ Delete Product", callback_data="delete_product"),
        InlineKeyboardButton("🗑️ Delete Category", callback_data="delete_category"),
        InlineKeyboardButton("🔄 Reset User Points", callback_data="reset_points"),
        InlineKeyboardButton("🚫 Ban User", callback_data="ban_user"),
        InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="back_to_main"),
    )
    return kb

async def categories_keyboard():
    kb = InlineKeyboardMarkup(row_width=1)
    async with aiosqlite.connect(DB_FILE) as db:
        async with db.execute("SELECT id, name FROM categories") as cursor:
            categories = await cursor.fetchall()
    if not categories:
        kb.add(InlineKeyboardButton("No categories available.", callback_data="no_cat"))
        return kb
    for cat_id, cat_name in categories:
        kb.insert(InlineKeyboardButton(cat_name, callback_data=f"category_{cat_id}"))
    kb.add(InlineKeyboardButton("⬅️ Back to Main Menu", callback_data="back_to_main"))
    return kb

async def accounts_keyboard(category_id: int):
    kb = InlineKeyboardMarkup(row_width=1)
    async with aiosqlite.connect(DB_FILE) as db:
        async with db.execute(
            "SELECT id, name, cost, stock FROM accounts WHERE cat_id = ? AND stock > 0", (category_id,)
        ) as cursor:
            accounts = await cursor.fetchall()
    if not accounts:
        kb.add(InlineKeyboardButton("No accounts available in this category.", callback_data="no_acc"))
        kb.add(InlineKeyboardButton("⬅️ Back to Categories", callback_data="shop"))
        return kb
    for acc_id, acc_name, cost, stock in accounts:
        kb.insert(InlineKeyboardButton(f"{acc_name} — {cost} pts (Stock: {stock})", callback_data=f"buy_{acc_id}"))
    kb.add(InlineKeyboardButton("⬅️ Back to Categories", callback_data="shop"))
    return kb

# --- Command Handlers ---

@dp.message_handler(commands=["start"])
async def cmd_start(message: types.Message):
    user_id = str(message.from_user.id)
    ref = message.get_args()

    if not await check_channels(int(user_id)):
        await message.answer(
            "🚫 You must join our channels to use this bot:\n"
            + "\n".join(REQUIRED_CHANNELS)
            + "\n\nAfter joining, please press /start again."
        )
        return

    if await user_banned(user_id):
        await message.answer("🚫 You are banned from using this bot.")
        return

    invited_by = ref if ref.isdigit() and ref != user_id else None

    await add_user(user_id, invited_by)

    # Award points only once per referred user
    if invited_by:
        ref_processed = (await get_user(user_id))[3]  # ref_processed
        if ref_processed == 0:
            await update_user_points(invited_by, 1)
            await mark_ref_processed(user_id)
            try:
                await bot.send_message(int(invited_by), f"🎉 Your invite link was used! You earned 1 point.")
            except Exception as e:
                logging.warning(f"Cannot notify inviter {invited_by}: {e}")

    admin_flag = is_admin(int(user_id))
    bot_username = (await bot.get_me()).username
    invite_link = f"https://t.me/{bot_username}?start={user_id}"

    keyboard = InlineKeyboardMarkup()
    keyboard.add(InlineKeyboardButton("🎁 Share your invite link", url=invite_link))

    await message.answer(
        "👋 Welcome to the Fortnite Shop Bot!\n\n"
        "Here you can earn points by inviting friends and spend them on Fortnite accounts!\n"
        "Use the buttons below to explore the shop, check your points, invite friends, or get help.",
        reply_markup=main_menu(admin_button=admin_flag),
    )

# --- Callback Handlers ---

@dp.callback_query_handler(lambda c: True)
async def callback_handler(callback: types.CallbackQuery):
    user_id = str(callback.from_user.id)
    data = callback.data
    admin_flag = is_admin(int(user_id))

    if not await check_channels(int(user_id)):
        try:
            await callback.message.edit_text(
                "🚫 You must join our channels to use this bot:\n"
                + "\n".join(REQUIRED_CHANNELS)
                + "\n\nAfter joining, please press /start again.",
                reply_markup=None,
            )
        except MessageNotModified:
            pass
        return

    if await user_banned(user_id):
        await callback.message.edit_text("🚫 You are banned from using this bot.")
        return

    pts = await get_points(user_id)

    try:
        if data == "points":
            await callback.message.edit_text(
                f"💰 Your current balance: <b>{pts} points</b>.\n\n"
                "Earn more points by inviting friends, then spend them in the shop!",
                reply_markup=main_menu(admin_button=admin_flag),
                parse_mode="HTML"
            )

        elif data == "invite":
            bot_username = (await bot.get_me()).username
            invite_link = f"https://t.me/{bot_username}?start={user_id}"
            kb = InlineKeyboardMarkup()
            kb.add(InlineKeyboardButton("🎁 Share your invite link", url=invite_link))
            await callback.message.edit_text(
                f"🎉 Share your invite link to earn points:\n{invite_link}",
                reply_markup=kb,
            )

        elif data == "shop":
            kb = await categories_keyboard()
            await callback.message.edit_text("🏪 Please choose a category:", reply_markup=kb)

        elif data.startswith("category_"):
            cat_id = int(data.split("_")[1])
            kb = await accounts_keyboard(cat_id)
            await callback.message.edit_text("🏪 Choose an account to buy:", reply_markup=kb)

        elif data.startswith("buy_"):
            acc_id = int(data.split("_")[1])
            async with aiosqlite.connect(DB_FILE) as db:
                async with db.execute("SELECT name, cost, login, password, stock FROM accounts WHERE id=?", (acc_id,)) as cursor:
                    acc = await cursor.fetchone()
            if not acc or acc[4] <= 0:
                await callback.message.edit_text(
                    "❌ This account is no longer available.",
                    reply_markup=main_menu(admin_button=admin_flag),
                )
                return

            name, cost, login, password, stock = acc
            if pts < cost:
                await callback.message.edit_text(
                    "❌ You don't have enough points.",
                    reply_markup=main_menu(admin_button=admin_flag),
                )
                return

            # Deduct points and reduce stock by 1
            await update_user_points(user_id, -cost)
            async with aiosqlite.connect(DB_FILE) as db:
                await db.execute("UPDATE accounts SET stock = stock - 1 WHERE id=?", (acc_id,))
                await db.commit()

            await callback.message.edit_text(
                f"✅ Purchase successful: {name}\n\n"
                f"Login: `{login}`\n"
                f"Password: `{password}`\n\n"
                f"Thank you for your purchase!",
                parse_mode="Markdown",
                reply_markup=None,
            )

        elif data == "help":
            await callback.message.edit_text(
                "Use the buttons to navigate.\n"
                "Invite friends to earn points.\n"
                "Buy Fortnite accounts with your points.\n"
                "If you have any questions, contact an administrator.",
                reply_markup=main_menu(admin_button=admin_flag),
            )

        elif data == "back_to_main":
            await callback.message.edit_text(
                "👋 Welcome to the Fortnite Shop Bot!\nUse the buttons below to get started:",
                reply_markup=main_menu(admin_button=admin_flag),
            )

        elif data == "admin_features":
            if not admin_flag:
                await callback.answer("🚫 You are not authorized.", show_alert=True)
                return
            await callback.message.edit_text(
                "👋 Welcome, Admin!\nUse the buttons below to manage the bot:",
                reply_markup=admin_menu(),
            )

        elif data == "add_category":
            if not admin_flag:
                await callback.answer("🚫 Unauthorized", show_alert=True)
                return
            await callback.message.edit_text("Please enter the new category name:")
            await AddCategoryStates.name.set()

        elif data == "add_account":
            if not admin_flag:
                await callback.answer("🚫 Unauthorized", show_alert=True)
                return
            async with aiosqlite.connect(DB_FILE) as db:
                async with db.execute("SELECT id, name FROM categories") as cursor:
                    cats = await cursor.fetchall()
            if not cats:
                await callback.message.edit_text("No categories found. Add a category first.", reply_markup=admin_menu())
                return
            kb = InlineKeyboardMarkup(row_width=1)
            for cat_id, cat_name in cats:
                kb.insert(InlineKeyboardButton(cat_name, callback_data=f"select_cat_{cat_id}"))
            await callback.message.edit_text("Select category for the new account:", reply_markup=kb)

        elif data.startswith("select_cat_"):
            if not admin_flag:
                await callback.answer("🚫 Unauthorized", show_alert=True)
                return
            cat_id = int(data.split("_")[2])
            async with dp.current_state(user=int(user_id)).proxy() as state_data:
                state_data['category'] = cat_id
            await callback.message.edit_text("Enter the account name:")
            await AddAccountStates.name.set()

        elif data == "delete_account":
            if not admin_flag:
                await callback.answer("🚫 Unauthorized", show_alert=True)
                return
            async with aiosqlite.connect(DB_FILE) as db:
                async with db.execute("SELECT id, name FROM accounts") as cursor:
                    accounts = await cursor.fetchall()
            if not accounts:
                await callback.message.edit_text("No accounts available to delete.", reply_markup=admin_menu())
                return
            kb = InlineKeyboardMarkup(row_width=1)
            for acc_id, acc_name in accounts:
                kb.insert(InlineKeyboardButton(f"{acc_name} (ID: {acc_id})", callback_data=f"delacc_{acc_id}"))
            kb.add(InlineKeyboardButton("⬅️ Back", callback_data="admin_features"))
            await callback.message.edit_text("Select an account to delete:", reply_markup=kb)

        elif data.startswith("delacc_"):
            if not admin_flag:
                await callback.answer("🚫 Unauthorized", show_alert=True)
                return
            acc_id = int(data.split("_")[1])
            async with aiosqlite.connect(DB_FILE) as db:
                await db.execute("DELETE FROM accounts WHERE id=?", (acc_id,))
                await db.commit()
            await callback.message.edit_text("✅ Account deleted successfully.", reply_markup=admin_menu())

        elif data == "reset_points":
            if not admin_flag:
                await callback.answer("🚫 Unauthorized", show_alert=True)
                return
            await callback.message.edit_text("Please enter the user ID to reset points for:")
            await AdminActions.reset_user_id.set()

        elif data == "ban_user":
            if not admin_flag:
                await callback.answer("🚫 Unauthorized", show_alert=True)
                return
            await callback.message.edit_text("Please enter the user ID to ban:")
            await AdminActions.ban_user_id.set()

        elif data == "delete_category":
            if not admin_flag:
                await callback.answer("🚫 Unauthorized", show_alert=True)
                return
            await callback.message.edit_text("🗑️ Send the category name or ID to delete:")
            await AdminActions.delete_category_name.set()

        elif data == "delete_product":
            if not admin_flag:
                await callback.answer("🚫 Unauthorized", show_alert=True)
                return
            await callback.message.edit_text("🗑️ Send the product (account) name or ID to delete:")
            await AdminActions.delete_product_name.set()

        else:
            await callback.answer("Unknown command or not implemented yet.", show_alert=True)

    except MessageNotModified:
        pass
    except Exception as e:
        logging.error(f"Error in callback for user {user_id}: {e}")
        try:
            await callback.message.edit_text(
                "❌ An error occurred. Please try again.",
                reply_markup=main_menu(admin_button=admin_flag),
            )
        except Exception:
            pass

# --- FSM Handlers for Add Category ---

@dp.message_handler(state=AddCategoryStates.name)
async def add_category_handler(message: types.Message, state: FSMContext):
    cat_name = message.text.strip()
    if not cat_name:
        await message.answer("Category name cannot be empty. Please enter again:")
        return
    try:
        async with aiosqlite.connect(DB_FILE) as db:
            await db.execute("INSERT INTO categories (name) VALUES (?)", (cat_name,))
            await db.commit()
        await message.answer(f"✅ Category '{cat_name}' added successfully!", reply_markup=admin_menu())
        await state.finish()
    except Exception as e:
        if "UNIQUE constraint failed" in str(e):
            await message.answer("Category with this name already exists. Enter a different name:")
        else:
            logging.error(f"Error adding category: {e}")
            await message.answer("❌ Failed to add category. Try again.")
            await state.finish()

# --- FSM Handlers for Add Account ---

@dp.message_handler(state=AddAccountStates.name)
async def add_account_name_handler(message: types.Message, state: FSMContext):
    await state.update_data(name=message.text.strip())
    await message.answer("Enter cost in points:")
    await AddAccountStates.next()

@dp.message_handler(state=AddAccountStates.cost)
async def add_account_cost_handler(message: types.Message, state: FSMContext):
    try:
        cost = int(message.text.strip())
        if cost < 0:
            raise ValueError()
        await state.update_data(cost=cost)
        await message.answer("Enter login:")
        await AddAccountStates.next()
    except ValueError:
        await message.answer("Cost must be a positive integer. Enter cost again:")

@dp.message_handler(state=AddAccountStates.login)
async def add_account_login_handler(message: types.Message, state: FSMContext):
    await state.update_data(login=message.text.strip())
    await message.answer("Enter password:")
    await AddAccountStates.next()

@dp.message_handler(state=AddAccountStates.password)
async def add_account_password_handler(message: types.Message, state: FSMContext):
    await state.update_data(password=message.text.strip())
    await message.answer("Enter stock quantity (number of accounts available):")
    await AddAccountStates.next()

@dp.message_handler(state=AddAccountStates.stock)
async def add_account_stock_handler(message: types.Message, state: FSMContext):
    try:
        stock = int(message.text.strip())
        if stock < 0:
            raise ValueError()
        data = await state.get_data()
        cat_id = data['category']
        name = data['name']
        cost = data['cost']
        login = data['login']
        password = data['password']

        async with aiosqlite.connect(DB_FILE) as db:
            await db.execute(
                "INSERT INTO accounts (cat_id, name, cost, login, password, stock) VALUES (?, ?, ?, ?, ?, ?)",
                (cat_id, name, cost, login, password, stock)
            )
            await db.commit()
        await message.answer(f"✅ Account '{name}' added successfully!", reply_markup=admin_menu())
        await state.finish()
    except ValueError:
        await message.answer("Stock must be a positive integer. Enter stock quantity again:")

# --- FSM Handlers for Admin Actions ---

@dp.message_handler(state=AdminActions.reset_user_id)
async def reset_points_handler(message: types.Message, state: FSMContext):
    target = message.text.strip()
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("UPDATE users SET pts = 0 WHERE user_id = ?", (target,))
        await db.commit()
    await message.answer(f"✅ Points reset for user {target}.", reply_markup=admin_menu())
    await state.finish()

@dp.message_handler(state=AdminActions.ban_user_id)
async def ban_user_handler(message: types.Message, state: FSMContext):
    target = message.text.strip()
    async with aiosqlite.connect(DB_FILE) as db:
        await db.execute("UPDATE users SET banned = 1 WHERE user_id = ?", (target,))
        await db.commit()
    await message.answer(f"🚫 User {target} has been banned.", reply_markup=admin_menu())
    await state.finish()

@dp.message_handler(state=AdminActions.delete_category_name)
async def delete_category_handler(message: types.Message, state: FSMContext):
    target = message.text.strip()
    async with aiosqlite.connect(DB_FILE) as db:
        if target.isdigit():
            await db.execute("DELETE FROM categories WHERE id = ?", (int(target),))
        else:
            await db.execute("DELETE FROM categories WHERE name = ?", (target,))
        await db.commit()
    await message.answer(f"✅ Category '{target}' deleted successfully.", reply_markup=admin_menu())
    await state.finish()

@dp.message_handler(state=AdminActions.delete_product_name)
async def delete_product_handler(message: types.Message, state: FSMContext):
    target = message.text.strip()
    async with aiosqlite.connect(DB_FILE) as db:
        if target.isdigit():
            await db.execute("DELETE FROM accounts WHERE id = ?", (int(target),))
        else:
            await db.execute("DELETE FROM accounts WHERE name = ?", (target,))
        await db.commit()
    await message.answer(f"✅ Product '{target}' deleted successfully.", reply_markup=admin_menu())
    await state.finish()

# --- Admin shortcut command ---

@dp.message_handler(commands=['admin'])
async def admin_panel(message: types.Message):
    if is_admin(message.from_user.id):
        await message.answer("👑 Admin Menu", reply_markup=admin_menu())
    else:
        await message.answer("🚫 You are not an admin.")

# --- Startup ---

async def on_startup(dp):
    await init_db()
    logging.info("Bot started successfully.")

if __name__ == "__main__":
    executor.start_polling(dp, on_startup=on_startup)
