STRINGS = {
    'en': {
        'nav': {
            'home': 'Home',
            'settings': 'Settings',
            'batch_mode': 'Batch Mode'
        },
        'btn': {
            'submit': 'Submit',
            'upload': 'Upload',
            'classify': 'Classify',
            'export': 'Export',
            'cancel': 'Cancel',
            'confirm': 'Confirm'
        },
        'lbl': {
            'taric_code': 'TARIC Code',
            'confidence': 'Confidence',
            'origin': 'Origin',
            'reasoning': 'Reasoning',
            'description': 'Description'
        },
        'msg': {
            'processing': 'Processing...',
            'classification_complete': 'Classification complete',
            'no_file': 'No file selected'
        },
        'err': {
            'upload_failed': 'Upload failed',
            'invalid_format': 'Invalid format',
            'generic': 'An error occurred'
        },
        'table': {
            'item': 'Item',
            'status': 'Status',
            'action': 'Action',
            'code': 'Code',
            'product': 'Product',
            'processing_summary': 'Processing Summary',
            'high': 'HIGH',
            'medium': 'MEDIUM',
            'low': 'LOW',
            'needs_edit': 'NEEDS EDIT',
            'all': 'All',
            'review_low_conf': 'Review Low Confidence Items',
            'line_number': '#',
            'description': 'Description',
            'taric': 'TARIC',
            'conf': 'Conf.',
            'origin': 'Origin',
            'pref': 'Pref?',
            'value': 'Value',
            'duty_rate': 'Duty Rate',
            'duty_amount': 'Duty €',
            'clarification_needed': 'Clarification Needed',
            'yes': 'Yes',
            'no': 'No',
            'status_success': 'Success',
            'status_error': 'Error',
            'status_warning': 'Warning',
            'status_pending': 'Pending'
        },
        'panel': {
            'item_details': 'Item Details',
            'clarification_needed': 'Clarification Needed',
            'add_details': 'Add Details',
            'accept_as_is': 'Accept as-is',
            'confidence': 'Confidence: ',
            'reasoning': 'Reasoning',
            'legal_notes': 'Legal Notes Applied',
            'reclassify_new_info': 'Re-classify with new info',
            'classification_logic': 'Classification Logic',
            'origin_pref_status': 'Origin & Preference Status',
            'req_docs': 'Required Documents',
            'analysis': 'Analysis',
            'origin_analysis': 'Origin Analysis',
            'invoice_value': 'Invoice Value:',
            'duty_rate': 'Duty Rate:',
            'calc_duty': 'Calculated Duty:',
            'total_landed_cost': 'Total Landed Cost:',
            'valuation_duty': 'Valuation & Duty',
            'errors_clarifications': 'Errors / Clarifications',
            'mark_reviewed': 'Mark as Reviewed',
            'tip_edit': 'Tip: Edit values directly in the table—changes save automatically.',
            'item_analysis': 'Item Analysis'
        },
        'upload': {
            'drag_drop': 'Drag and Drop Invoices',
            'supports_formats': 'Supports PDF, Excel, CSV, or Images (OCR)',
            'select_files': 'Select Files',
            'add_context': 'Additional Context (optional)',
            'placeholder_context': 'Paste any additional context here: emails, special instructions, material specs, origin certificates, etc.',
            'chars_count': '0 / 2000 characters',
            'start_processing': 'Start Processing',
            'primary_invoice': 'Primary Invoice',
            'supporting_doc': 'Supporting Doc',
            'set_primary': 'Set as Primary'
        },
        'header': {
            'title': 'Customs Assistant',
            'new_session': 'New Session'
        },
        'tabs': {
            'classification': 'Classification',
            'origin': 'Origin',
            'ecj': 'ECJ',
            'bti': 'BTI'
        },
        'landing': {
            'what_needed': 'What do you need?',
            'investigate': 'Investigate',
            'complex_items': 'Complex or new items',
            'interactive': 'Interactive reasoning',
            'attach_images': 'Attach images, ask follow-ups',
            'start_investigation': 'Start Investigation',
            'process_export': 'Process & Export',
            'upload_ocr': 'Upload invoices/docs (OCR)',
            'classify_all': 'Classify all line items',
            'review_export': 'Review → Export CSV/XML',
            'process_files': 'Process Files'
        },
        'chat': {
            'placeholder': 'Describe the product to classify...',
            'send': 'Send',
            'press_enter': 'Press Enter to send',
            'describe_product': 'Describe a product to classify it.',
            'click_example': 'Click an example to try:',
            'welcome': '👋 **Welcome to Customs Assistant!**',
            'help_with': "I'll help you with:",
            'help_classification': '- **Classification** - Find the correct TARIC code for your product',
            'help_origin': '- **Origin** - Check if it qualifies for preferential treatment',
            'help_valuation': '- **Valuation** - Calculate customs value and duties',
            'ask_product': '**What product would you like to classify?**',
            'ask_describe': '_Describe it in detail (material, function, intended use) or upload an image._',
            'image_attached': '📷 Image attached',
            'received': 'Received',
            'analyzing': 'Analyzing...',
            'error_occured': 'Sorry, an error occurred:',
            'searching_ecj': 'Searching for relevant ECJ rulings...',
            'origin_pending': 'Origin analysis pending...',
            'searching_bti': 'Searching for BTI decisions...',
            'new_conversation': 'New',
            'clear_image': 'Clear',
            'back': 'Back'
        },
        'ocr': {
            'complete': 'OCR Complete',
            'back': 'Back',
            'confirm_process': 'Confirm & Process',
            'confirm_all': 'Confirm All & Process',
            'verify_docs': 'Verify Documents',
            'side_by_side': 'Side by Side',
            'doc_only': 'Document Only',
            'text_only': 'Text Only',
            'orig_doc': 'Original Document',
            'upload_preview': 'Upload a document to preview',
            'extracted_text': 'Extracted Text',
            'editable': 'Editable',
            'placeholder': 'OCR text will appear here...',
            'edit_tip': 'Edit directly to correct OCR errors',
            'processing': 'Processing documents...',
            'running': 'Running OCR to extract text',
            'issues': 'Potential Issues Detected',
            'review_tip': 'Please review and correct the extracted text if needed.'
        },
        'results': {
            'classification_reasoning': 'Classification Reasoning',
            'relevant_rulings': 'Relevant Ruling(s)',
            'no_rulings': 'No relevant rulings found.',
            'no_ecj_found': 'No relevant ECJ rulings found for this classification.',
            'bti_decisions': 'BTI Decision(s)',
            'no_bti_found': 'No BTI decisions found for this classification code.',
            'explanation': 'Explanation',
            'applicable_rules': 'Applicable Rules',
            'conditions_meet': 'Conditions to Meet',
            'export_audit': '📄 Export Audit Trail',
            'review_items': 'Review Items',
            'csv': 'CSV',
            'xml': 'XML',
            'processing': 'Processing:',
            'starting': 'Starting...',
            'processing_line': 'Processing line',
            'processing_complete': '✅ Processing Complete!',
            'error': 'Error:',
            'origin_appear': 'Origin analysis will appear when you specify a country.',
            'ecj_appear': 'Relevant rulings will appear after classification.',
            'bti_appear': 'BTI decisions will appear after classification.'
        },
        'modal': {
            'provide_clarification': 'Provide Clarification',
            'whats_needed': "What's needed:",
            'add_more_details': 'Add more details:',
            'placeholder_context': 'Provide additional context.',
            'skip': 'Skip for now',
            'accept': 'Accept as-is',
            'reclassify': 'Re-classify',
            'export_checklist': 'Export Checklist',
            'reviewed_low_conf': "I've reviewed low-confidence items",
            'export_filtered': 'Export Only High/Medium',
            'export_all': 'Export All (with Flags)',
            'cancel': 'Cancel'
        }
    },
    'bg': {
        'nav': {
            'home': 'Начало',
            'settings': 'Настройки',
            'batch_mode': 'Пакетен режим'
        },
        'btn': {
            'submit': 'Изпрати',
            'upload': 'Качи',
            'classify': 'Класифицирай',
            'export': 'Експорт',
            'cancel': 'Отказ',
            'confirm': 'Потвърди'
        },
        'lbl': {
            'taric_code': 'ТАРИК Код',
            'confidence': 'Увереност',
            'origin': 'Произход',
            'reasoning': 'Обосновка',
            'description': 'Описание'
        },
        'msg': {
            'processing': 'Обработка...',
            'classification_complete': 'Класификацията е завършена',
            'no_file': 'Няма избран файл'
        },
        'err': {
            'upload_failed': 'Качването неуспешно',
            'invalid_format': 'Невалиден формат',
            'generic': 'Възникна грешка'
        },
        'table': {
            'item': 'Артикул',
            'status': 'Статус',
            'action': 'Действие',
            'code': 'Код',
            'product': 'Продукт',
            'processing_summary': 'Обобщение на обработката',
            'high': 'ВИСОКА',
            'medium': 'СРЕДНА',
            'low': 'НИСКА',
            'needs_edit': 'ЗА РЕДАКЦИЯ',
            'all': 'Всички',
            'review_low_conf': 'Преглед на ниска увереност',
            'line_number': '#',
            'description': 'Описание',
            'taric': 'ТАРИК',
            'conf': 'Увер.',
            'origin': 'Произход',
            'pref': 'Преф?',
            'value': 'Стойност',
            'duty_rate': 'Мито %',
            'duty_amount': 'Мито €',
            'clarification_needed': 'Нужно уточнение',
            'yes': 'Да',
            'no': 'Не',
            'status_success': 'Успех',
            'status_error': 'Грешка',
            'status_warning': 'Предупреждение',
            'status_pending': 'Чакащо'
        },
        'panel': {
            'item_details': 'Детайли за артикул',
            'clarification_needed': 'Нужно уточнение',
            'add_details': 'Добави детайли',
            'accept_as_is': 'Приеми',
            'confidence': 'Увереност: ',
            'reasoning': 'Обосновка',
            'legal_notes': 'Правни бележки',
            'reclassify_new_info': 'Прекласифицирай с нова информация',
            'classification_logic': 'Логика на класификация',
            'origin_pref_status': 'Произход и преференции',
            'req_docs': 'Необходими документи',
            'analysis': 'Анализ',
            'origin_analysis': 'Анализ на произход',
            'invoice_value': 'Стойност по фактура:',
            'duty_rate': 'Мито %:',
            'calc_duty': 'Изчислено мито:',
            'total_landed_cost': 'Обща стойност:',
            'valuation_duty': 'Стойност и мита',
            'errors_clarifications': 'Грешки / Уточнения',
            'mark_reviewed': 'Маркирай като прегледано',
            'tip_edit': 'Съвет: Редактирайте стойностите директно в таблицата — промените се запазват автоматично.',
            'item_analysis': 'Анализ на артикул'
        },
        'upload': {
            'drag_drop': 'Плъзнете и пуснете фактури',
            'supports_formats': 'Поддържа PDF, Excel, CSV или Изображения (OCR)',
            'select_files': 'Избери файлове',
            'add_context': 'Допълнителен контекст (опционално)',
            'placeholder_context': 'Поставете допълнителен контекст тук: имейли, специални инструкции, спецификации, сертификати за произход и др.',
            'chars_count': '0 / 2000 знака',
            'start_processing': 'Започни обработка',
            'primary_invoice': 'Основна фактура',
            'supporting_doc': 'Поддържащ документ',
            'set_primary': 'Задай като основен'
        },
        'header': {
            'title': 'Митнически Асистент',
            'new_session': 'Нова Сесия'
        },
        'tabs': {
            'classification': 'Класификация',
            'origin': 'Произход',
            'ecj': 'Съдебни решения',
            'bti': 'ОТИ'
        },
        'landing': {
            'what_needed': 'Какво ви трябва?',
            'investigate': 'Разследване',
            'complex_items': 'Сложни или нови артикули',
            'interactive': 'Интерактивно обосноваване',
            'attach_images': 'Прикачи снимки, задай въпроси',
            'start_investigation': 'Започни разследване',
            'process_export': 'Обработка и Експорт',
            'upload_ocr': 'Качи фактури/документи (OCR)',
            'classify_all': 'Класифицирай всички редове',
            'review_export': 'Преглед → Експорт CSV/XML',
            'process_files': 'Обработи файлове'
        },
        'chat': {
            'placeholder': 'Опишете продукта за класификация...',
            'send': 'Изпрати',
            'press_enter': 'Натиснете Enter за изпращане',
            'describe_product': 'Опишете продукт за класификация.',
            'click_example': 'Кликнете върху пример:',
            'welcome': '👋 **Добре дошли в Митнически Асистент!**',
            'help_with': "Ще ви помогна с:",
            'help_classification': '- **Класификация** - Намиране на правилния ТАРИК код',
            'help_origin': '- **Произход** - Проверка за преференциално третиране',
            'help_valuation': '- **Стойност** - Изчисляване на митническа стойност и мита',
            'ask_product': '**Какъв продукт искате да класифицирате?**',
            'ask_describe': '_Опишете го подробно (материал, функция, употреба) или качете снимка._',
            'image_attached': '📷 Прикачена снимка',
            'received': 'Получено',
            'analyzing': 'Анализиране...',
            'error_occured': 'Съжаляваме, възникна грешка:',
            'searching_ecj': 'Търсене на съдебни решения...',
            'origin_pending': 'Анализ на произхода...',
            'searching_bti': 'Търсене на ОТИ решения...',
            'new_conversation': 'Нов',
            'clear_image': 'Изчисти',
            'back': 'Назад'
        },
        'ocr': {
            'complete': 'OCR Завършен',
            'back': 'Назад',
            'confirm_process': 'Потвърди и Обработи',
            'side_by_side': 'Екран до екран',
            'doc_only': 'Само Документ',
            'text_only': 'Само Текст',
            'orig_doc': 'Оригинален документ',
            'upload_preview': 'Качете документ за преглед',
            'extracted_text': 'Извлечен текст',
            'editable': 'Редактируем',
            'placeholder': 'OCR текстът ще се появи тук...',
            'edit_tip': 'Редактирайте директно за забелязани грешки',
            'processing': 'Обработка на документ...',
            'running': 'Извличане на текст чрез OCR',
            'issues': 'Открити потенциални проблеми',
            'review_tip': 'Моля прегледайте и коригирайте извлечения текст.'
        },
        'results': {
            'classification_reasoning': 'Обосновка на класификацията',
            'relevant_rulings': 'Съдебни решения',
            'no_rulings': 'Няма намерени решения.',
            'no_ecj_found': 'Няма намерени решения на СЕС за тази класификация.',
            'bti_decisions': 'ОТИ Решения',
            'no_bti_found': 'Няма намерени ОТИ решения за този код.',
            'explanation': 'Обяснение',
            'applicable_rules': 'Приложими правила',
            'conditions_meet': 'Условия за изпълнение',
            'export_audit': '📄 Експорт на одитна следа',
            'review_items': 'Преглед на артикули',
            'csv': 'CSV',
            'xml': 'XML',
            'processing': 'Обработка:',
            'starting': 'Стартиране...',
            'processing_line': 'Обработка на ред',
            'processing_complete': '✅ Обработката завърши!',
            'error': 'Грешка:',
            'origin_appear': 'Анализът на произхода ще се покаже, когато посочите държава.',
            'ecj_appear': 'Релевантните решения ще се покажат след класификация.',
            'bti_appear': 'ОТИ решенията ще се покажат след класификация.'
        },
        'modal': {
            'provide_clarification': 'Предостави уточнение',
            'whats_needed': 'Какво е нужно:',
            'add_more_details': 'Добави детайли:',
            'placeholder_context': 'Предостави допълнителен контекст.',
            'skip': 'Пропусни',
            'accept': 'Приеми',
            'reclassify': 'Прекласифицирай',
            'export_checklist': 'Списък за експорт',
            'reviewed_low_conf': 'Прегледах артикулите с ниска увереност',
            'export_filtered': 'Експорт само Висока/Средна',
            'export_all': 'Експорт всички (с флагове)',
            'cancel': 'Отказ'
        }
    }
}

DEFAULT_LANG = 'bg'

def t(key: str, lang: str = None) -> str:
    """
    Retrieve a translated string.
    
    Args:
        key (str): Dot-separated key (e.g., 'btn.submit').
        lang (str, optional): Language code ('en' or 'bg'). Defaults to None.
        
    Returns:
        str: The translated string or the key if not found.
    """
    if lang is None:
        lang = DEFAULT_LANG
    
    parts = key.split('.')
    value = STRINGS.get(lang, STRINGS.get(DEFAULT_LANG, {}))
    
    for part in parts:
        if isinstance(value, dict):
            value = value.get(part)
        else:
            return key
            
    return value if isinstance(value, str) else key
