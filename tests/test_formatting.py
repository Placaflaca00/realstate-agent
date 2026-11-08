"""Bold in replies: marked by the code with **…**, shown by Telegram as HTML; prices, areas and the advisor's name in
bold also when the AI wrote the text."""
from app.channels.formatting import plain, telegram_html


def test_marked_parts_and_key_data_are_bold_and_everything_else_is_escaped():
    text = ("👀 Estás viendo **Casa <linda> & grande** (DEMO-001)\n💰 **Desde USD 80.993** · en pozo\n"
            "Mide 41,5 m², de USD 80.993 a USD 89.890 o Gs. 6.500.000 / mes.\n\nMaría Cecilia Calcena")
    assert telegram_html(text) == (
        "👀 Estás viendo <b>Casa &lt;linda&gt; &amp; grande</b> (DEMO-001)\n💰 <b>Desde USD 80.993</b> · en pozo\n"
        "Mide <b>41,5 m²</b>, de <b>USD 80.993</b> a <b>USD 89.890</b> o <b>Gs. 6.500.000 / mes</b>.\n\n"
        "<b>María Cecilia Calcena</b>")  # the conftest's advisor
    assert plain(text).startswith("👀 Estás viendo Casa <linda> & grande (DEMO-001)\n💰 Desde USD 80.993")


def test_a_lone_mark_written_by_the_ai_does_not_break_the_message():
    assert telegram_html("Precio **USD 100.000") == "Precio <b>USD 100.000</b>"
