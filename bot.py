import os
import logging
import tempfile
from pathlib import Path
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ConversationHandler, ContextTypes, filters
)
from pypdf import PdfReader, PdfWriter
from PIL import Image
import io

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# States
WAIT_PDF, WAIT_NEW_NAME, WAIT_COVER_CHOICE, WAIT_COVER_IMAGE = range(4)

# ─── /start ───────────────────────────────────────────────
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 سلام!\n\n"
        "من می‌تونم اسم و کاور (thumbnail) PDF تو رو عوض کنم.\n\n"
        "📄 لطفاً PDF خودت رو برام بفرست تا شروع کنیم."
    )
    return WAIT_PDF

# ─── دریافت PDF ───────────────────────────────────────────
async def receive_pdf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document

    if not doc.file_name.lower().endswith('.pdf'):
        await update.message.reply_text("⚠️ لطفاً فقط فایل PDF بفرست.")
        return WAIT_PDF

    msg = await update.message.reply_text("⏳ در حال دریافت فایل...")

    file = await doc.get_file()
    tmp = tempfile.mkdtemp()
    pdf_path = os.path.join(tmp, doc.file_name)
    await file.download_to_drive(pdf_path)

    context.user_data['pdf_path'] = pdf_path
    context.user_data['original_name'] = doc.file_name
    context.user_data['tmp_dir'] = tmp

    await msg.edit_text(
        f"✅ فایل «{doc.file_name}» دریافت شد!\n\n"
        "✏️ حالا اسم جدید برای فایل بفرست (بدون .pdf)\n"
        "مثلاً: گزارش_ماهانه"
    )
    return WAIT_NEW_NAME

# ─── دریافت اسم جدید ──────────────────────────────────────
async def receive_new_name(update: Update, context: ContextTypes.DEFAULT_TYPE):
    new_name = update.message.text.strip()

    # پاکسازی کاراکترهای ممنوع
    invalid_chars = ['/', '\\', ':', '*', '?', '"', '<', '>', '|']
    for ch in invalid_chars:
        new_name = new_name.replace(ch, '_')

    if not new_name:
        await update.message.reply_text("⚠️ اسم نمی‌تونه خالی باشه. دوباره بفرست:")
        return WAIT_NEW_NAME

    if not new_name.lower().endswith('.pdf'):
        new_name = new_name + '.pdf'

    context.user_data['new_name'] = new_name

    keyboard = [
        [InlineKeyboardButton("🖼 آپلود عکس جدید", callback_data="upload_cover")],
        [InlineKeyboardButton("⏭ بدون تغییر کاور", callback_data="skip_cover")],
    ]
    await update.message.reply_text(
        f"✅ اسم جدید: «{new_name}»\n\n"
        "🖼 آیا می‌خوای کاور (تصویر جلد) PDF رو هم عوض کنی؟",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
    return WAIT_COVER_CHOICE

# ─── انتخاب کاور ──────────────────────────────────────────
async def cover_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "upload_cover":
        await query.edit_message_text(
            "🖼 لطفاً عکس کاور جدید رو بفرست.\n"
            "(فرمت‌های JPG, PNG, WEBP قبول می‌شن)"
        )
        return WAIT_COVER_IMAGE

    elif query.data == "skip_cover":
        await query.edit_message_text("⏳ در حال پردازش فایل...")
        return await finalize(update, context, cover_path=None)

# ─── دریافت عکس کاور ──────────────────────────────────────
async def receive_cover(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # عکس می‌تونه به صورت photo یا document بیاد
    if update.message.photo:
        photo = update.message.photo[-1]  # بزرگترین سایز
        file = await photo.get_file()
        ext = 'jpg'
    elif update.message.document:
        doc = update.message.document
        if not doc.mime_type or not doc.mime_type.startswith('image/'):
            await update.message.reply_text("⚠️ لطفاً فقط عکس بفرست.")
            return WAIT_COVER_IMAGE
        file = await doc.get_file()
        ext = doc.file_name.split('.')[-1].lower() if '.' in doc.file_name else 'jpg'
    else:
        await update.message.reply_text("⚠️ لطفاً یک تصویر بفرست.")
        return WAIT_COVER_IMAGE

    tmp_dir = context.user_data['tmp_dir']
    cover_path = os.path.join(tmp_dir, f'cover.{ext}')
    await file.download_to_drive(cover_path)

    msg = await update.message.reply_text("⏳ در حال پردازش فایل...")
    context.user_data['processing_msg'] = msg
    return await finalize(update, context, cover_path=cover_path)

# ─── ساخت PDF نهایی ──────────────────────────────────────
async def finalize(update: Update, context: ContextTypes.DEFAULT_TYPE, cover_path):
    pdf_path = context.user_data['pdf_path']
    new_name = context.user_data['new_name']
    tmp_dir = context.user_data['tmp_dir']

    try:
        output_path = os.path.join(tmp_dir, new_name)

        if cover_path:
            # تبدیل عکس کاور به PDF یک‌صفحه‌ای
            img = Image.open(cover_path).convert('RGB')
            cover_pdf_path = os.path.join(tmp_dir, '_cover_page.pdf')
            img.save(cover_pdf_path, 'PDF', resolution=150)

            # خواندن PDF اصلی و کاور
            cover_reader = PdfReader(cover_pdf_path)
            original_reader = PdfReader(pdf_path)

            writer = PdfWriter()

            # صفحه اول = کاور جدید
            writer.add_page(cover_reader.pages[0])

            # بقیه صفحات اصلی (از صفحه دوم به بعد، اگه وجود داشت)
            if len(original_reader.pages) > 1:
                for page in original_reader.pages[1:]:
                    writer.add_page(page)

        else:
            # فقط تغییر اسم
            reader = PdfReader(pdf_path)
            writer = PdfWriter()
            for page in reader.pages:
                writer.add_page(page)

        # ذخیره فایل خروجی
        with open(output_path, 'wb') as f:
            writer.write(f)

        # ارسال فایل به کاربر
        effective_message = update.message if update.message else update.callback_query.message

        with open(output_path, 'rb') as f:
            await effective_message.reply_document(
                document=f,
                filename=new_name,
                caption=(
                    f"✅ فایل آماده شد!\n\n"
                    f"📄 اسم: {new_name}\n"
                    f"🖼 کاور: {'تغییر یافت ✅' if cover_path else 'بدون تغییر'}\n\n"
                    "برای شروع مجدد /start بزن."
                )
            )

    except Exception as e:
        logger.error(f"Error processing PDF: {e}")
        effective_message = update.message if update.message else update.callback_query.message
        await effective_message.reply_text(
            f"❌ خطا در پردازش فایل:\n{str(e)}\n\nبرای شروع مجدد /start بزن."
        )
    finally:
        # پاکسازی فایل‌های موقت
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)
        context.user_data.clear()

    return ConversationHandler.END

# ─── لغو ─────────────────────────────────────────────────
async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tmp_dir = context.user_data.get('tmp_dir')
    if tmp_dir:
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)
    context.user_data.clear()
    await update.message.reply_text("❌ عملیات لغو شد. برای شروع مجدد /start بزن.")
    return ConversationHandler.END

# ─── main ─────────────────────────────────────────────────
def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise ValueError("متغیر محیطی TELEGRAM_BOT_TOKEN تنظیم نشده!")

    app = Application.builder().token(token).build()

    conv_handler = ConversationHandler(
        entry_points=[
            CommandHandler('start', start),
            MessageHandler(filters.Document.PDF, receive_pdf),
        ],
        states={
            WAIT_PDF: [
                MessageHandler(filters.Document.PDF, receive_pdf),
            ],
            WAIT_NEW_NAME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_new_name),
            ],
            WAIT_COVER_CHOICE: [
                CallbackQueryHandler(cover_choice),
            ],
            WAIT_COVER_IMAGE: [
                MessageHandler(filters.PHOTO | filters.Document.IMAGE, receive_cover),
            ],
        },
        fallbacks=[CommandHandler('cancel', cancel)],
        allow_reentry=True,
    )

    app.add_handler(conv_handler)

    print("🤖 ربات در حال اجراست...")
    app.run_polling(drop_pending_updates=True)

if __name__ == '__main__':
    main()
